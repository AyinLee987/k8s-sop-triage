"""Paired read-only replay of the with-links and with-checks JSON Lines interfaces."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from drift_batch_replay import _times, worker
from drift_step_replay import _snapshots

from scripts import redecision
from triage import cart_claim, holmes_io, trajectory
from triage.redecision import require


def _answer(history, checks, counts):
    msg = {k: v for k, v in history[-1].items() if k != "token_count"}
    report, final = holmes_io.diagnosis_block(msg["content"])
    value = checks["format"]
    require(value["state"] == "checked" and value["final"] == final)
    require(value["readable"] is (trajectory.parse_report({"result": msg["content"]}) is not None))
    require(value["scope_supported"] is (cart_claim._report(msg) is not None))
    require(
        (value["batch"] == "complete")
        is bool(report is not None and holmes_io.valid_batch_claims(report.get("root_causes")))
    )
    counts[final] += 1
    for key in ("readable", "scope_supported", "v4_filter"):
        counts[key] += int(value[key] is True)
    counts["multiple"] += value["framing"] == "multiple"
    counts["located"] += "punctuation" in value
    counts["ambiguous"] += value.get("punctuation", {}).get("ambiguous", False)
    routes = checks["routes"]
    require((routes["state"] == "checked") is value["scope_supported"])
    if routes["state"] == "checked":
        counts["route_reports"] += bool(routes["fields"])
        counts["route_fields"] += len(routes["fields"])
        counts["route_rows"] += sum(len(item["rows"]) for item in routes["fields"])
        counts["recognized"] += routes["recognized"]
        counts["compared"] += routes["compared"]


def run():
    counts = Counter()
    elapsed = {k: [] for k in ("baseline", "checks", "difference")}
    n = 0
    with worker("links") as base, worker("checks") as extended:
        for index, (_, history, _) in enumerate(redecision.histories()):
            for prefix, phase in _snapshots(history):
                n += 1
                wire = (
                    json.dumps(
                        {"messages": prefix, "phase": phase, "compacted": False},
                        ensure_ascii=False,
                        allow_nan=False,
                        separators=(",", ":"),
                    ).encode()
                    + b"\n"
                )
                if index % 2:
                    result, ns = extended(wire, n)
                    current, before = base(wire, n)
                else:
                    current, before = base(wire, n)
                    result, ns = extended(wire, n)
                require(current["state"] == "ready" and current["phase"] == phase)
                counts[phase] += 1
                if phase == "answer":
                    _answer(prefix, result.pop("answer_checks"), counts)
                    for key, value in zip(elapsed, (before, ns, ns - before), strict=True):
                        elapsed[key].append(value)
                require(holmes_io._same_json(current, result))
    require(counts["tools"] == counts["replies"] == 451 and counts["answer"] == 24)
    require(counts["readable"] == 20 and counts["scope_supported"] == 19)
    require(counts["malformed"] == counts["nonfinal"] == 2)
    require(counts["route_reports"] == counts["route_fields"] == 1)
    require(counts["recognized"] == counts["compared"] == 6 and counts["route_rows"] == 5)
    return {"prefixes": n, "counts": counts, "answer_ms": {k: _times(v) for k, v in elapsed.items()}}


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - never print historical inputs or responses
        sys.exit("Could not verify paired answer checks.")
