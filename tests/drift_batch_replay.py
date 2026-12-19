"""Check two independent JSONL workers at all completed learning boundaries. No archived tool calls run."""

from __future__ import annotations

import json
import math
import statistics
import subprocess
import sys
from collections import Counter
from contextlib import contextmanager
from itertools import pairwise
from pathlib import Path
from queue import Queue
from threading import Thread
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import redecision
from triage import decision_drift, drift_prompt, holmes_io
from triage.redecision import require

PYTHON = [sys.executable, "-B", "-I", "-S"]
SINGLE = [*PYTHON, str(ROOT / "scripts" / "decision_drift.py"), "--stdin", "--after-replies", "--json"]
STREAM = [*PYTHON, str(ROOT / "scripts" / "dispatch_review.py"), "--jsonl", "--verified-batch"]


def _unpack(line, number):
    packet = holmes_io.parse_object(line.decode("utf8"))
    require(packet.keys() == {"sequence", "review"})
    require(type(packet["sequence"]) is int and packet["sequence"] == number)
    return packet["review"]


@contextmanager
def worker(mode, *, timeout=45):
    command = [*STREAM[:-1], "--verified-step"] if mode in ("step", "links", "checks") else [*STREAM, mode]
    if mode in ("links", "checks"):
        command.append("with-" + mode)
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as proc:
        requests, responses = Queue(), Queue()

        def exchange():
            # Bound both a stuck write and a missing flush without timing queue scheduling.
            try:
                while (wire := requests.get()) is not None:
                    start = perf_counter_ns()
                    proc.stdin.write(wire)
                    proc.stdin.flush()
                    line = proc.stdout.readline()
                    responses.put((line, perf_counter_ns() - start))
                    del wire, line
            except (ValueError, OSError):
                responses.put((b"", 0))

        thread = Thread(target=exchange, daemon=True)
        thread.start()

        def read(wire, number):
            requests.put(wire)
            line, elapsed = responses.get(timeout=timeout)
            return _unpack(line, number), elapsed

        try:
            yield read
            proc.stdin.close()
            require(proc.wait(timeout=30) == 0 and proc.stdout.read() == b"")
        finally:
            requests.put(None)
            if proc.poll() is None:
                proc.kill()
            thread.join(timeout=5)
            require(not thread.is_alive())


def _times(ns):
    ms = sorted(v / 1e6 for v in ns)
    return {
        "n": len(ms),
        "median_ms": round(statistics.median(ms), 3),
        "p95_ms": round(ms[math.ceil(0.95 * len(ms)) - 1], 3),
        "max_ms": round(ms[-1], 3),
    }


def _oracle(h):
    full = decision_drift.locate(h, compacted=False)
    require(full and full["last"] == "answer")
    actions = decision_drift.verified_actions(full)
    points = [i for i, m in enumerate(h) if m["role"] == "assistant"]
    require(len(points) == full["turns"])
    first = []
    for t, (prev, i) in enumerate(pairwise(points), 1):
        batch = [v for v in actions if v["turn"] == t]
        require(all(v["issued"] is not None and v["verified_from"] <= t + 1 for v in batch))
        if not first and batch:
            first = batch
        expected = {
            "version": 1,
            "turn": t,
            "replies": i - prev - 1,
            "actions": [drift_prompt._tool_note(v) for v in batch],
        }
        earliest = [{"turn": v["turn"], **drift_prompt._tool_note(v, earlier=v["turn"] < t)} for v in first]
        wire = (
            json.dumps(
                {"messages": h[:i], "compacted": False},
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            ).encode()
            + b"\n"
        )
        yield wire, expected, earliest, t == len(points) // 2


def run():
    total = Counter()
    timings = {k: [] for k in ("one_shot", "current_paired", "first_paired", "current", "first")}
    with worker("current") as current, worker("with-first") as first:
        for _, h, _ in redecision.histories():
            total["runs"] += 1
            for wire, expected, earliest, paired in _oracle(h):
                total.update(
                    batches=1,
                    bytes=len(wire),
                    actions=len(expected["actions"]),
                    replies=expected["replies"],
                    with_actions=int(bool(expected["actions"])),
                    with_first=int(bool(earliest)),
                    earlier=int(bool(earliest and earliest[0]["turn"] < expected["turn"])),
                )
                if paired:
                    start = perf_counter_ns()
                    reply = subprocess.run(SINGLE, input=wire, capture_output=True, check=True, timeout=45)
                    timings["one_shot"].append(perf_counter_ns() - start)
                    require(
                        not reply.stderr
                        and holmes_io._same_json(holmes_io.parse_object(reply.stdout.decode()), expected)
                    )
                pair = [("current", current), ("first", first)]
                if total["batches"] % 2:
                    pair.reverse()
                for name, read in pair:
                    note, elapsed = read(wire, total["batches"])
                    wanted = {"state": "ready", **expected}
                    if name == "first":
                        wanted["first_verified"] = earliest
                    require(holmes_io._same_json(note, wanted))
                    timings[name].append(elapsed)
                    if paired:
                        timings[name + "_paired"].append(elapsed)
    require(
        total["runs"] == len(timings["one_shot"]) == 24
        and total["batches"] == 451
        and total["replies"] == 898
    )
    return {
        "counts": total,
        "timing": {k: _times(v) for k, v in timings.items()},
        "first_read_ms": {k: round(timings[k][0] / 1e6, 3) for k in ("current", "first")},
    }


if __name__ == "__main__":
    try:
        print(json.dumps(run(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - never expose a response or process input
        sys.exit("Could not verify completed batch streams.")
