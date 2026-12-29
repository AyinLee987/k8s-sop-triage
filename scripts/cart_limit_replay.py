"""Replay the preregistered R174 switchbacks. Only export a completed private run."""

from __future__ import annotations

import argparse
from itertools import pairwise
from pathlib import Path
from statistics import median

from experiments.business import cart_limit_probe as client
from scripts import cart_limit_counts as c
from scripts import cart_limit_timing as timing
from scripts import harness_session as h
from triage.log_time import NS

FILE = Path(__file__).resolve().parents[1] / "docs" / "CART_LIMIT.json"
require = c.require
LATE = NS // 10
THRESHOLD = 25_000_000
SCHEDULE = client.PERIOD_NS * (client.COUNT - 1)
TIMES = ("post_ns", "get_ns", "elapsed_ns")
CPU = ("leaf", "parent")


def integer(value):
    return type(value) is int and 0 <= value < 2**53


def vector(row, length):
    require(type(row) is list and len(row) == length and all(map(integer, row)))


def subtract(first, last):
    values = [b - a for a, b in zip(first, last, strict=True)]
    require(all(map(integer, values)))
    return values


def check_reading(obs, limit):
    require(obs.keys() == {"start", "stop", "leaf", "parent", "queue", "health"})
    require(
        integer(obs["start"]) and integer(obs["stop"]) and obs["stop"] >= obs["start"]
    )
    for part in CPU:
        vector(obs[part], 6)
        require(obs[part][:2] == [c.QUOTA[limit], 100000])
        require(obs[part][2] <= obs[part][3])
    require(obs["health"].keys() == set(c.TYPES))
    for kind in c.TYPES:
        vector(obs["health"][kind], 3)
    require(
        obs["queue"].keys() == {"packets", "drops"}
        and all(map(integer, obs["queue"].values()))
    )


def difference(first, last):
    require(first["stop"] < last["start"])
    result = {"span_ns": last["start"] - first["start"]}
    for part in CPU:
        x = subtract(first[part][2:], last[part][2:])
        require(x[0] <= x[1])
        result[part] = x
    for kind in c.TYPES:
        result[kind] = subtract(first["health"][kind], last["health"][kind])
    for name in ("packets", "drops"):
        delta = last["queue"][name] - first["queue"][name]
        require(integer(delta))
        result[name] = delta
    return result


def summary(values):
    """Nanosecond median and nearest-rank 95th percentile, including only complete responses."""
    values = sorted(values)
    if not values:
        return None
    return [median(values), values[(95 * len(values) - 1) // 100]]


def natural(row):
    require(row.keys() == {"total", "slow", "products", "failed", "GET", "POST"})
    n = row["total"]
    require(
        integer(n)
        and all(integer(row[k]) and row[k] <= n for k in ("slow", "products", "failed"))
    )
    require(len(row["POST"]) + len(row["GET"]) + row["products"] <= n)
    result = {}
    for method, ok in (("POST", 302), ("GET", 200)):
        for item in row[method]:
            vector(item, 2)
            require(100 <= item[0] <= 599)
        values = [ms * 1_000_000 for status, ms in row[method] if status == ok]
        result[method] = [len(values), len(row[method]) - len(values), summary(values)]
    return result


def client_summary(rows):
    require(type(rows) is list and len(rows) == client.COUNT)
    valid = []
    for seq, row in enumerate(rows, 1):
        stub = "2000-01-01T00:00:00.000000Z"
        msg = client._row(h.encode({**row, "start_utc": stub, "end_utc": stub}))
        require(
            row.keys() == msg.keys() - {"start_utc", "end_utc"} and row["seq"] == seq
        )
        if row["item"] and row["recommendations"] and row["error"] is None:
            valid.append(row)
    return {
        "complete": len(valid),
        "max_late_ns": max(r["late_ns"] for r in rows),
        "errors": sum(r["error"] is not None for r in rows),
        "missing_recommendations": sum(
            not r["recommendations"] and not r["error"] for r in rows
        ),
        "missing_item": sum(not r["item"] and not r["error"] for r in rows),
        **{key: summary(r[key] for r in valid) for key in TIMES},
    }


def window(raw, i):
    require(
        raw.keys()
        == {
            "stage",
            "arm",
            "limit",
            "natural",
            "background",
            "readings",
            "rows",
            "duration_ns",
            "wall_reversals",
        }
    )
    arm = c.ORDER[i - 1]
    limit = "30m" if arm == "A" else "300m"
    require(
        integer(raw["stage"])
        and raw["stage"] == i
        and raw["arm"] == arm
        and raw["limit"] == limit
    )
    readings = raw["readings"]
    require(type(readings) is list and len(readings) == 3)
    for reading in readings:
        check_reading(reading, limit)
    idle, test = [difference(x, y) for x, y in pairwise(readings)]
    observed = natural(raw["natural"])
    stats = client_summary(raw["rows"])
    duration = raw["duration_ns"]
    starts = [(r["seq"] - 1) * client.PERIOD_NS + r["late_ns"] for r in raw["rows"]]
    last = max(t + r["elapsed_ns"] for t, r in zip(starts, raw["rows"], strict=True))
    require(integer(duration) and duration == last - min(starts))
    require(integer(raw["wall_reversals"]) and raw["wall_reversals"] <= client.COUNT)
    bg = None
    if raw["background"] is not None:
        first, last_read = raw["background"]
        bg = timing.inside(first, last_read)
    valid = (
        bg is not None
        and bg["count"] > 0
        and stats["complete"] == client.COUNT
        and stats["max_late_ns"] <= LATE
        and duration >= SCHEDULE - LATE
        and raw["natural"]["total"] > 0
        and 35 * NS <= idle["span_ns"] <= 60 * NS
        and all(
            t["packets"] > 0
            and t["drops"] == 0
            and all(t[p][1] > 0 for p in CPU)
            and all(sum(t[k]) > 0 for k in c.TYPES)
            for t in (idle, test)
        )
    )
    return {
        "stage": i,
        "arm": arm,
        "limit": limit,
        "valid": valid,
        "natural": observed,
        "background": bg,
        "idle": idle,
        "test": test,
        "client": stats,
        "wall_reversals": raw["wall_reversals"],
    }


def contrast(left, right):
    low, high = sorted((left, right), key=lambda x: x["arm"])
    require(low["arm"] == "A" and high["arm"] == "B")
    bg1, bg2 = low["background"], high["background"]
    ratio = None
    if bg1 and bg2 and min(bg1["count"], bg2["count"]):
        a = bg1["count"] * bg2["span_ns"]
        b = bg2["count"] * bg1["span_ns"]
        ratio = min(a, b) / max(a, b)
    shifts = {}
    for key in TIMES:
        x, y = low["client"][key], high["client"][key]
        shifts[key] = [i - j for i, j in zip(x, y, strict=True)] if x and y else None
    valid = low["valid"] and high["valid"] and ratio is not None and ratio >= 0.7
    return {
        "stages": [low["stage"], high["stage"]],
        "valid": valid,
        "rate_ratio": ratio,
        **shifts,
    }


def replay(raw):
    require(type(raw) is list and len(raw) == len(c.ORDER))
    stages = [window(data, i) for i, data in enumerate(raw, 1)]
    for left, right in pairwise(raw):
        difference(left["readings"][-1], right["readings"][0])
    pairs = [contrast(*stages[i : i + 2]) for i in range(0, len(stages), 2)]
    effects = [p["elapsed_ns"][0] for p in pairs if p["valid"]]
    passed = (
        len(effects) == 4
        and min(effects) >= 0
        and sum(x >= THRESHOLD for x in effects) >= 3
    )
    return {
        "windows": stages,
        "pairs": pairs,
        "eligible": len(effects) == 4,
        "repeat": passed,
    }


def read_window(folder, i):
    row = h.get(folder / f"stage-{i}.json")
    client_log = (folder / f"raw-{i}.txt").read_text(encoding="utf8")
    original = client.parse_monotonic(client_log)
    require(all(row[k] == v for k, v in original.items()))
    aggregates = h.get(folder / f"aggregate-{i}.json")
    if row["background"] is not None:
        for point, lines in zip(row["background"], aggregates, strict=True):
            require(point["totals"] == timing.counters(lines))
    return row


def validate_cleanup(progress):
    require(
        len(progress) >= 4
        and progress[-4].endswith(" finished")
        and progress[-3].endswith(" delay False qdisc noqueue 0: root refcnt 2")
        and " removed " in progress[-2]
        and progress[-1].endswith(" original identity intact")
    )


def export(folder):
    validate_cleanup((folder / "progress").read_text(encoding="utf8").splitlines())
    controls = h.get(folder / "controls.json")
    require(controls["before"]["products"] > 0 and controls["confirm"]["slow"] >= 15)
    rows = []
    epochs = set()
    for i in range(1, len(c.ORDER) + 1):
        row = read_window(folder, i)
        for obs in row["readings"]:
            epochs.add(obs["health"].pop("epoch"))
        rows.append(row)
    require(len(epochs) == 1)
    base = rows[0]["readings"][0]["start"]
    for row in rows:
        for obs in row["readings"]:
            obs["start"] -= base
            obs["stop"] -= base
    replay(rows)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-private", type=Path)
    args = parser.parse_args()
    data = h.get(FILE)
    if args.verify_private:
        require(data == export(args.verify_private))
    print(h.encode(replay(data)))


if __name__ == "__main__":
    main()
