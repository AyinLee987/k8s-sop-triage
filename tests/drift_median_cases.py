"""Frozen, synthetic, independently written payment cases. No archived conversation required."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage import decision_sample, decision_series
from triage.redecision import require

_DIGESTS = {
    "x": "3c3fdd94b00607b08bc63fbebc59db2650caeadee2745927344f7aecee6091be",
    "y": "4f41856d72f743a07375d5617eeae5104435bab23868bc7f720c81d0bf5b119c",
}


def cases():
    for author, digest in _DIGESTS.items():
        path = Path(__file__).parent / "fixtures" / f"drift_median_{author}.json"
        data = path.read_bytes().replace(b"\r\n", b"\n")
        require(hashlib.sha256(data).hexdigest() == digest)
        items = json.loads(data)
        require(len(items) == 10 and sum(x["error"] for x in items) == 5)
        for i, row in enumerate(items, 1):
            require(row["id"] == f"{author}{i:02d}" and type(row["error"]) is bool and row["why"])
            if row["error"]:
                # Independent check for these specific authored examples, not
                # general extraction logic. The list follows a single count.
                (item,) = row["report"]["root_causes"]
                count, *values = map(int, re.findall(r"[0-9]+", item["evidence"][0]))
                require(count == len(values) and row["median"] == median(values))
                require(sorted(values)[(count - 1) // 2] == sorted(values)[count // 2])
                require(row["field"] in ("cause", "explains"))
            yield row


def _score(case, finding):
    if not case["error"]:
        return "false_alarm" if finding else "quiet"
    if not finding:
        return "miss"
    if finding["field"] != "root_causes.0." + case["field"] or finding["median_ms"] != case["median"]:
        return "wrong"
    return "exact"


def evaluate(check=decision_sample.check):
    totals = {"previous": Counter(), "candidate": Counter()}
    rows = []
    for case in cases():
        message = {"role": "assistant", "content": json.dumps(case["report"], ensure_ascii=False)}
        result = {
            "previous": _score(case, decision_series.check(message, 1)),
            "candidate": _score(case, check(message)),
        }
        for key, status in result.items():
            totals[key][status] += 1
        rows.append({"id": case["id"], **result})
    return {"totals": totals, "cases": rows}


if __name__ == "__main__":
    print(json.dumps(evaluate(), sort_keys=True, allow_nan=False))
