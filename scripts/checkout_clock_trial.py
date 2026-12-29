"""Offline R151. Keep every timed order, even when its log clock is unreliable.

The public data preserve relative times and counters. Source user, order,
transaction and pod identities were checked before de-identification.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from experiments.business import checkout_probe_client as client
from scripts import checkout_clock_bounds as clock
from scripts import checkout_probe_choice as choice
from scripts import checkout_probe_marks as marks
from scripts import checkout_probe_replay as study
from scripts.checkout_probe_replay import require
from scripts.harness_session import encode

SOURCE = Path(__file__).resolve().parents[1] / "docs" / "CHECKOUT_CLOCK_TRIAL.json"
TIMES = {"payload", "markers", "clocks"}


def measurements(item, i, previous_end):
    """Check single-flight RPCs, including the untimed warmups and AddItem time."""
    require(type(item) is dict and TIMES <= item.keys())
    data, triplets, ticks = (item[k] for k in ("payload", "markers", "clocks"))
    parsed = client.parse(encode(data))
    require(parsed["valid"] and parsed["stage"] == i)
    _, ready, records = data
    require(
        type(triplets) is list
        and type(ticks) is list
        and len(records) == len(triplets) == len(ticks)
    )
    samples = []
    earliest = latest = None
    for row, mark, tick in zip(records, triplets, ticks, strict=True):
        seq, _, late, add, elapsed, _ = row
        sample = [mark, tick, elapsed]
        clock.classify(*sample)
        before, w0, m1, m2, _, after = tick
        m0 = m1 - before
        if previous_end is None:
            require(i == seq == 0 and w0 == m0 == 0)
        else:
            require(previous_end + add + (sum(ready) if seq == 0 else 0) <= m0)
        if seq >= 2:
            # All scheduled AddItem starts must admit one common monotonic
            # origin between completion of the prior RPC and the current m0.
            delta = (seq - 2) * client.PERIOD_NS + late
            lower, upper = previous_end - delta, m0 - add - delta
            earliest = lower if earliest is None else max(earliest, lower)
            latest = upper if latest is None else min(latest, upper)
            require(earliest <= latest)
        previous_end = m2 + after
        samples.append(sample)
    return parsed, samples, previous_end


def audit(samples, prior_sent):
    """R149 validity per window, including warmups. Reasons can overlap."""
    prior = prior_sent
    backwards = 0
    for (start, _, sent), _, _ in samples:
        backwards += prior is not None and start <= prior
        prior = sent
    try:
        marks.verify([x[0] for x in samples], [x[2] for x in samples])
        old_ok = not backwards
    except ValueError:
        old_ok = False
    return old_ok, backwards


def replay(data):
    require(type(data) is dict and data.keys() == {"check", "windows"})
    check, windows = data["check"], data["windows"]
    require(type(check) is dict and check.keys() == TIMES)
    require(type(windows) is list and len(windows) == len(choice.ORDER))
    _, smoke, last = measurements(check, 0, None)
    smoke_ok, _ = audit(smoke, None)
    previous = None
    prior_sent = smoke[-1][0][2]
    old_ok = []
    backwards = same = 0
    reasons, states = Counter(), Counter()
    decisions, timings = [], []
    for i, item in enumerate(windows, 1):
        parsed, samples, last = measurements(item, i, last)
        physical = study.window_probes(item, i, previous, clocked=True)
        start = samples[0][1]
        elapsed = last - (start[2] - start[0])
        require(elapsed <= (item["after"]["at"] - study.page(item["before"])) * 1e9)
        valid, crossed = audit(samples, prior_sent)
        if valid:
            old_ok.append(i)
        backwards += crossed
        row = {"stage": i, "delay": item["delay"]}
        for lane in "AB":
            evidence = [
                x
                for j, x in enumerate(samples)
                if j >= 2 and client.direction(i, j) == lane
            ]
            probes = {k: physical[lane if k == "D" else k] for k in choice.ALL}
            d = row[lane] = choice.bounded(evidence, probes)
            whole = choice.judge([x[2] for x in evidence], probes)
            same += d["business"] == whole["business"]
            for x in evidence:
                detail = clock.classify(*x)
                reasons.update(detail["reasons"])
                states[detail["state"]] += 1
        decisions.append(row)
        timings.append(parsed)
        previous = item["after"]
        prior_sent = samples[-1][0][2]
    result = choice.summarize(decisions, clocked=True)
    # A live R149 run would have stopped, whereas the independent count
    # below still evaluates every subsequent window on its own merits.
    legacy_prefix = next(
        (i - 1 for i in range(1, len(windows) + 1) if i not in old_ok), len(windows)
    )
    result.update(
        {
            "timed": sum(states.values()),
            "states": dict(states),
            "reasons": dict(reasons),
            "legacy_valid_stages": old_ok,
            "legacy_prefix_windows": legacy_prefix if smoke_ok else 0,
            "cross_order_nonincreasing": backwards,
            "same_as_whole_rpc": same,
            "max_late_ms": max(t["max_late_ms"] for t in timings),
            "unresolved": sum(
                d[k]["business"] == "undetermined" for d in decisions for k in "AB"
            ),
        }
    )
    return decisions, timings, result


def read(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=marks.fields)


def main():
    try:
        rows, _, result = replay(read(SOURCE))
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as ex:
        print(f"Invalid R151 export: {ex}")
        return 2
    print("window target lane slow_min slow_max state four five")
    for row in rows:
        for lane in "AB":
            d = row[lane]
            print(
                row["stage"],
                row["delay"],
                lane,
                d["lower"],
                d["upper"],
                d["business"],
                d["four"],
                d["five"],
            )
    print(encode(result))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
