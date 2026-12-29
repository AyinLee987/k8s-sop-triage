"""Recompute the R149 comparison from de-identified probe and serial checkout records.

Only pre-validated, single-tenant order triplets are exported. The anonymous file
preserves time differences but cannot validate the original identity bindings.
"""

from __future__ import annotations

import json
from pathlib import Path

from experiments.business import checkout_probe_client as client
from experiments.business.checkout_probe_pair import PODS
from scripts import catalog_live_probe as probe
from scripts import checkout_probe_choice as choice
from scripts import checkout_probe_marks as marks
from scripts.harness_session import encode
from scripts.liveness_windows import natural

SOURCE = Path(__file__).resolve().parents[1] / "docs" / "CHECKOUT_PROBE_PAIR.json"
SIDES = "ABTPXQ"


def require(ok):
    if not ok:
        raise ValueError("unverified checkout measurement")


def page(item):
    require(type(item) is dict and item.keys() == {"at", "took", "values"})
    at, took = item["at"], item["took"]
    require(
        all(type(n) in (int, float) and 0 <= n < 2**53 for n in (at, took))
        and at + took > at
    )
    require(type(item["values"]) is dict and item["values"].keys() == set(SIDES))
    for side, value in item["values"].items():
        identity = {
            "namespace": "copy",
            "uid": side,
            "epoch": "1",
            "container": "server",
            "pod": PODS[side],
        }
        require(type(value) is dict and identity.items() <= value.items())
    return at + took


def calls(item, i):
    data = item["payload"]
    parsed = client.parse(encode(data))
    require(parsed["valid"] and parsed["stage"] == i)
    timings = marks.verify(item["markers"], [r[4] for r in data[2]])
    return timings, parsed


def span_ns(payload):
    """Lower bound using sequential readiness, warmups, then scheduled AddItem calls."""
    _, ready, records = payload
    setup = sum(ready) + sum(r[3] + r[4] for r in records[:2])
    last = max(
        (seq - 2) * client.PERIOD_NS + late + add + rpc
        for seq, _, late, add, rpc, _ in records[2:]
    )
    return setup + last


def window_probes(item, i, previous, *, clocked=False):
    """Verify the window and the six physical probes before mapping them to lanes."""
    require(
        type(item) is dict
        and item.keys()
        == {
            "stage",
            "delay",
            "completed",
            "queue",
            "before",
            "after",
            "payload",
            "markers",
            *({"clocks"} if clocked else set()),
        }
    )
    code = choice.ORDER[i - 1]
    require(
        type(item["stage"]) is int
        and item["stage"] == i
        and item["delay"] == (None if code == "-" else code)
    )
    require(item["completed"] is True)
    q = item["queue"]
    if code == "-":
        require(q is None)
    else:
        require(
            type(q) is dict
            and q.keys() <= {"packets", "drops"}
            and all(natural(v) for v in q.values())
        )
    a, b = item["before"], item["after"]
    start = page(a)
    page(b)
    if previous is None:
        require(a["at"] == 0)
    else:
        require(a["at"] >= page(previous) + 20)
    require(b["at"] > start and (b["at"] - start) * 1e9 >= span_ns(item["payload"]))
    physical = {}
    for side in SIDES:
        baseline = previous["values"][side] if previous else None
        physical[side] = probe.compare(
            a["values"][side], b["values"][side], previous=baseline
        )
        require(physical[side]["valid"])
    return physical


def measure(item, i, previous, prior_sent):
    require(type(item) is dict and {"payload", "markers"} <= item.keys())
    lag, parsed = calls(item, i)
    require(prior_sent < item["markers"][0][0])
    physical = window_probes(item, i, previous)
    row = {"stage": i, "delay": item["delay"]}
    for lane in "AB":
        times = [
            v
            for seq, v in enumerate(lag)
            if seq >= 2 and client.direction(i, seq) == lane
        ]
        inputs = {k: physical[lane if k == "D" else k] for k in choice.ALL}
        row[lane] = choice.judge(times, inputs)
    return row, parsed


def replay(data):
    require(type(data) is dict and data.keys() == {"check", "windows"})
    check = data["check"]
    require(type(check) is dict and check.keys() == {"payload", "markers"})
    calls(check, 0)
    require(check["markers"][0][0] == 0)
    prior_sent = check["markers"][-1][2]
    require(type(data["windows"]) is list and len(data["windows"]) == len(choice.ORDER))
    previous = None
    decisions = []
    timings = []
    for i, item in enumerate(data["windows"], 1):
        answer, parsed = measure(item, i, previous, prior_sent)
        decisions.append(answer)
        timings.append(parsed)
        previous = item["after"]
        prior_sent = item["markers"][-1][2]
    return decisions, timings, choice.summarize(decisions)


def main():
    if not SOURCE.exists():
        print(
            "R149 stopped at window 4. See scripts.checkout_clock_stop for the "
            "partial record or scripts.checkout_clock_trial for R151."
        )
        return 2
    try:
        data = json.loads(
            SOURCE.read_text(encoding="utf-8"), object_pairs_hook=marks.fields
        )
        decisions, _, result = replay(data)
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as ex:
        print(f"Invalid export: {ex}")
        return 2
    for row in decisions:
        for lane in "AB":
            d = row[lane]
            print(
                row["stage"],
                row["delay"],
                lane,
                round(d["median_ms"], 3),
                d["slow"],
                d["success"],
                d["four"],
                d["five"],
            )
    print(encode(result))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
