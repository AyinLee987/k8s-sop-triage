"""Compare opt-in incident observations with the CLI on all completed training batches."""

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1])]

from scripts import redecision
from triage import holmes_io, incident_scope

_CLI = Path(__file__).resolve().parents[1] / "scripts" / "dispatch_review.py"


def run():
    totals = Counter(
        traces=0, batches=0, snapshots=0, retractions=0, affected=0, early=0
    )
    records = []
    for number, (_, history, _) in enumerate(redecision.histories(), 1):
        prefixes = [
            history[:k]
            for k, m in enumerate(history)
            if m["role"] == "assistant" and history[k - 1]["role"] == "tool"
        ]
        lines = [
            json.dumps(p, allow_nan=False, ensure_ascii=False).encode("utf8") + b"\n"
            for p in prefixes
        ]
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-S",
                str(_CLI),
                "--jsonl",
                "--incident-scope",
            ],
            input=b"".join(lines),
            capture_output=True,
            check=True,
            timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        redecision.require(not result.stderr)
        first = positives = 0
        active = False
        for i, (prefix, output) in enumerate(
            zip(prefixes, result.stdout.splitlines(), strict=True), 1
        ):
            note = incident_scope.review(prefix)
            expected = note or {"version": 1, "state": "no_notice", "through_turn": i}
            redecision.require(
                holmes_io._same_json(
                    {"sequence": i, "review": expected}, holmes_io.parse_object(output)
                )
            )
            totals["retractions"] += int(active and not note)
            active = bool(note)
            positives += int(active)
            if active and not first:
                first = i
        totals.update(traces=1, batches=len(prefixes), snapshots=positives)
        if first:
            totals.update(affected=1, early=int(first < len(prefixes)))
            records.append(
                {
                    "trace": number,
                    "first": first,
                    "batches": len(prefixes),
                    "snapshots": positives,
                }
            )
    redecision.require(totals["traces"] == 24 and totals["batches"] == 451)
    return {"counts": totals, "traces": records}


if __name__ == "__main__":
    try:
        print(json.dumps(run(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - withhold private tool output, client stderr and labels
        sys.exit("Could not verify incident scope observations.")
