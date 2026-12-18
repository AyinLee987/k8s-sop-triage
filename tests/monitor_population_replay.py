"""Compare two scope checks on completed batches, before the next decision.

Run with python -B -I -S tests/monitor_population_replay.py [--stream].
All times are one-based batch positions. A zero first position means no check.
Each final minimum is a lower bound within one investigation. Repeated prefixes
and the two kinds of minimum are never pooled into one count of requests.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from itertools import pairwise
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import dispatch_review, holmes_io, monitor_log_scope, monitor_population

_require = dispatch_review._require
_CLI = Path(__file__).resolve().parents[1] / "scripts" / "dispatch_review.py"


def _histories():
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
    for path in paths:
        raw = holmes_io.read_response(path)
        _require(type(raw["num_compactions"]) is int and raw["num_compactions"] == 0)
        messages = holmes_io.evidence_history(raw)
        _require(
            messages[-1]["role"] == "assistant" and not messages[-1].get("tool_calls")
        )
        # No terminal text, saved tool archive or grades enter either observer.
        yield messages[:-1]


def _check(note, turn, issued_turns, *, population):
    if note is None:
        return
    names = (
        ("visible", "count_min", "rank_min")
        if population
        else ("visible_5xx", "monitor_5xx")
    )
    _require(
        note["state"] == "check_scope"
        and note["through_turn"] == turn
        and all(
            type(note[k]) is int and note[k] >= 0
            for k in (*names, "through_turn", "unaccounted_min")
        )
    )
    visible = note[names[0]]
    bound = (
        max(note["count_min"], note["rank_min"])
        if population
        else visible - note["monitor_5xx"]
    )
    _require(0 < note["unaccounted_min"] == bound <= visible)
    sources = note["sources"]
    _require(isinstance(sources, list) and sources)
    seen = set()
    for source in sources:
        _require(
            all(
                type(source[k]) is int and source[k] > 0
                for k in ("issued", "turn", "first_line", "distinct")
            )
        )
        n = source["issued"]
        _require(
            n not in seen
            and n <= len(issued_turns)
            and issued_turns[n - 1] == source["turn"]
        )
        seen.add(n)
    _require(sum(s["distinct"] for s in sources) == visible)


def _timeline(messages, *, capture=None):
    prefix, pending, issued_turns = [], set(), []
    old, new = [], []
    for message in messages:
        role = message["role"]
        if role == "assistant":
            _require(not pending)
            batch = message["tool_calls"]
            pending = {req["id"] for req in batch}
            _require(pending and len(pending) == len(batch))
            issued_turns.extend([len(old) + 1] * len(batch))
            prefix.append({"role": role, "tool_calls": batch})
        elif role == "tool":
            prefix.append(message)
            pending.remove(message["tool_call_id"])
            if pending:
                continue
            # Freeze both decisions as soon as this batch is complete.
            snapshot = prefix.copy()
            turn, _ = dispatch_review._inventory(snapshot, complete=True)
            _require(turn == len(old) + 1)
            if turn == 1:
                _require(monitor_log_scope._summary(snapshot))
            for population, review, output in (
                (False, monitor_log_scope.review, old),
                (True, monitor_population.review, new),
            ):
                note = review(snapshot)
                _check(note, turn, issued_turns, population=population)
                output.append(note)
            if capture is not None:
                capture.append(
                    json.dumps(
                        snapshot,
                        ensure_ascii=False,
                        allow_nan=False,
                        separators=(",", ":"),
                    ).encode()
                    + b"\n"
                )
        else:
            _require(role in ("system", "user") and not old and not pending)
            if role == "user":
                prefix.append({"role": role, "content": message["content"]})
    _require(not pending and old and len(old) == len(new))
    return old, new


def _summary(notes):
    first = next((i for i, value in enumerate(notes, 1) if value), 0)
    last = notes[-1]
    return {
        "first": first,
        "positive_snapshots": sum(map(bool, notes)),
        "retractions": sum(bool(a and not b) for a, b in pairwise(notes)),
        "before_last_batch": int(0 < first < len(notes)),
        "final": int(bool(last)),
        "final_min": last["unaccounted_min"] if last else 0,
    }


def _compare(old, new):
    _require(len(old) == len(new) > 0)
    both = _summary(old), _summary(new)
    left, right = (r["first"] for r in both)
    both[0]["final_visible_5xx"] = old[-1]["visible_5xx"] if old[-1] else 0
    both[0]["final_monitor_5xx"] = old[-1]["monitor_5xx"] if old[-1] else 0
    for k in ("visible", "count_min", "rank_min"):
        both[1]["final_" + k] = new[-1][k] if new[-1] else 0
    counts = Counter(
        batches=len(old),
        both_final=int(bool(old[-1] and new[-1])),
        population_only_final=int(bool(new[-1] and not old[-1])),
        five_xx_only_final=int(bool(old[-1] and not new[-1])),
        population_only_snapshots=sum(
            bool(b and not a) for a, b in zip(old, new, strict=True)
        ),
        five_xx_only_snapshots=sum(
            bool(a and not b) for a, b in zip(old, new, strict=True)
        ),
        population_first=int(bool(left and right and right < left)),
        five_xx_first=int(bool(left and right and left < right)),
        same_first=int(bool(left and left == right)),
        population_lead_batches=max(0, left - right) if left and right else 0,
    )
    for name, summary in zip(("five_xx", "population"), both, strict=True):
        counts[name + "_ever"] += int(bool(summary["first"]))
        for key, value in summary.items():
            if key != "first":
                counts[f"{name}_{key}"] += value
    if new[-1]:
        counts["population_rank_only"] += not new[-1]["count_min"]
        counts["population_count_only"] += not new[-1]["rank_min"]
        counts["population_rank_stronger"] += new[-1]["rank_min"] > new[-1]["count_min"]
        counts["population_count_stronger"] += (
            new[-1]["count_min"] > new[-1]["rank_min"]
        )
        counts["population_only_final_min"] += (
            new[-1]["unaccounted_min"] if not old[-1] else 0
        )
    return counts, {"batches": len(old), "five_xx": both[0], "population": both[1]}


def _stream(lines, notes):
    args = [
        sys.executable,
        "-B",
        "-I",
        "-S",
        str(_CLI),
        "--jsonl",
        "--population-scope",
    ]
    result = subprocess.run(
        args,
        input=b"".join(lines),
        capture_output=True,
        timeout=120,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    _require(not result.stderr)
    stats = Counter(sessions=1)
    for i, (line, note, reply) in enumerate(
        zip(lines, notes, result.stdout.splitlines(), strict=True), 1
    ):
        direct = monitor_population.inspect(holmes_io.parse_json(line))
        _require(
            direct["through_turn"] == i
            and direct["state"] in ("check_scope", "no_verified_excess", "unavailable")
        )
        expected = direct if direct["state"] == "check_scope" else None
        _require(holmes_io._same_json(note, expected))
        _require(
            holmes_io._same_json(
                holmes_io.parse_object(reply), {"sequence": i, "review": direct}
            )
        )
        stats["equal"] += 1
        stats["positive"] += int(bool(note))
        stats[direct["state"]] += 1
    return stats


def run(*, stream=False):
    counts, wire, records = Counter(), Counter(), []
    for n, history in enumerate(_histories(), 1):
        lines = [] if stream else None
        old, new = _timeline(iter(history), capture=lines)
        totals, record = _compare(old, new)
        counts.update(totals)
        records.append({"trace": n, **record})
        if stream:
            wire.update(_stream(lines, new))
    _require(len(records) == 24 and counts["batches"] == 451)
    _require(
        counts["five_xx_final"] == counts["both_final"] + counts["five_xx_only_final"]
    )
    _require(
        counts["population_final"]
        == counts["both_final"] + counts["population_only_final"]
    )
    report = {
        "traces": len(records),
        "model_calls": 0,
        "counts": counts,
        "records": records,
    }
    if stream:
        _require(
            wire["equal"] == counts["batches"]
            and wire["positive"] == counts["population_positive_snapshots"]
        )
        report["stream"] = wire
    return report


if __name__ == "__main__":
    try:
        _require(sys.argv[1:] in ([], ["--stream"]))
        print(
            json.dumps(run(stream=len(sys.argv) == 2), sort_keys=True, allow_nan=False)
        )
    except Exception:  # noqa: BLE001 - never print private messages, paths or subprocess errors
        sys.exit("Could not verify the completed scope checks.")
