"""One historical table. Substitute one synthetic count pair at a time, in memory only."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision
from triage import decision_drift, drift_prompt, holmes_io
from triage.redecision import require

# Review coordinates from ROUTE_COUNTS.md are archive positions. Establish
# the issue numbers from call IDs independently of the runtime check.
# archive base/three, before time filter, after time filter
_CONTROL = {
    "GET /": ((35, 38), (249, 109), (204, 93)),
    "GET /product": ((37, 29), (1230, 111), (1027, 96)),
    "GET /cart": ((32, 34), (775, 101), (641, 85)),
    "POST /cart/checkout": ((36, 33), (99, 20), (79, 17)),
    "POST /cart": ((31, 39), (273, 0), (222, 0)),
    "POST /setCurrency": ((66, 67), (208, 0), (124, 0)),
}
_CURRENCY = "POST /setCurrency"


def _numbers(history, archive):
    calls = {}
    turn = 0
    for msg in history:
        if msg["role"] == "assistant":
            turn += 1
            for call in msg.get("tool_calls") or ():
                require(call["id"] not in calls)
                calls[call["id"]] = (turn, len(calls) + 1)
    return {
        route: [calls[archive[n - 1]["tool_call_id"]] for n in indices]
        for route, (indices, _, _) in _CONTROL.items()
    }


def _verify(history, numbers, expected, compared):
    step = drift_prompt.verified_step(history, phase="answer", compacted=False, with_checks=True)
    checks = step.pop("answer_checks")
    require(holmes_io._same_json(step, drift_prompt.verified_step(history, phase="answer", compacted=False)))
    routes = checks["routes"]
    require(routes["recognized"] == 6 and routes["compared"] == compared)
    require(len(routes["fields"]) == int(bool(expected)))
    if not expected:
        return
    (field,) = routes["fields"]
    require(field["field"] == "root_causes.0.evidence.0")
    require(len(field["rows"]) == len(expected) and {row["route"] for row in field["rows"]} == expected)
    for row in field["rows"]:
        label = row["route"]
        a, b = row["base"], row["three"]
        require([(item["turn"], item["issued"]) for item in (a, b)] == numbers[label])
        require((a["matched"], b["matched"]) == _CONTROL[label][1])
        require((a["available"], b["available"]) == _CONTROL[label][2])
        require((a["total"] != b["total"]) == (label == "GET /product"))


def _draft(values):
    table = "12 分钟 frontend 日志：" + "，".join(
        f"{route} {n} 次中 {m} 次≥100ms" for route, (n, m) in values.items()
    )
    report = {"root_causes": [{"object": "frontend", "cause": "control", "evidence": [table]}]}
    return {"role": "assistant", "content": json.dumps(report, ensure_ascii=False)}


def run():
    history, archive = next((h, a) for run, h, a in redecision.histories() if run == "FL07-r2")
    numbers = _numbers(history, archive)
    original = decision_drift.pending(history, compacted=False)
    require(original["turn"] == 29 and original["terminal"]["kind"] == "check_shipper_count")
    expected = set(_CONTROL) - {_CURRENCY}
    _verify(history, numbers, expected, 6)
    counters = Counter(original=1)
    after = {r: info[2] for r, info in _CONTROL.items()}
    _verify([*history[:-1], _draft(after)], numbers, set(), 6)
    counters["all_after"] += 1
    for route, (_, before, window) in _CONTROL.items():
        _verify([*history[:-1], _draft({**after, route: before})], numbers, {route}, 6)
        counters["one_before"] += 1
        if before[1] != window[1]:
            for mixed in ((before[0], window[1]), (window[0], before[1])):
                _verify([*history[:-1], _draft({**after, route: mixed})], numbers, set(), 5)
                counters["mixed"] += 1
    require(holmes_io._same_json(original, decision_drift.pending(history, compacted=False)))
    return counters


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - do not print report content or log data
        sys.exit("Unable to verify count controls.")
