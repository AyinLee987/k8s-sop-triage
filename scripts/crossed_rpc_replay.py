"""R176. Replay an isolated crossed-call collection and verify deployment controls."""

from __future__ import annotations

import argparse
from fractions import Fraction
from pathlib import Path

from scripts import crossed_rpc_timings as rpc
from scripts import harness_session as h

FILE = Path(__file__).resolve().parents[1] / "docs" / "CROSSED_RPC.json"
require = rpc.require
ROLES = "ABXY"
TYPES = ("Liveness", "Readiness")


def delta(a, b, size):
    require(type(a) is type(b) is list and len(a) == len(b) == size)
    require(
        all(
            type(x) is int and type(y) is int and 0 <= x <= y < 2**53
            for x, y in zip(a, b, strict=True)
        )
    )
    return [y - x for x, y in zip(a, b, strict=True)]


def compare(i, pre, post):
    """Only counter deltas survive export. Successful probes do not time business calls."""
    config = rpc.scene(i)
    for x in (pre, post):
        require(set(x) == {"at", "health", "events", "logs", "cpu", "queue"})
        require(x["health"].keys() == {"epoch", "X", "Y"})
        require(x["cpu"].keys() == x["events"].keys() == set(ROLES))
        require(x["logs"].keys() == set("XY"))
    require(pre["health"]["epoch"] == post["health"]["epoch"])
    cpu = {}
    events = {}
    for role in ROLES:
        first, last = pre["cpu"][role], post["cpu"][role]
        names = {"server", "relay"} if role in "XY" else {"client"}
        require(first.keys() == last.keys() == names | {"parent"})
        cpu[role] = {}
        for name in sorted(first):
            a, b = first[name], last[name]
            require(a[:2] == b[:2] and len(a) == len(b) == 6)
            cpu[role][name] = a[:2] + delta(a[2:], b[2:], 4)
        notices = {}
        earlier = pre["events"][role]
        later = post["events"][role]
        require(earlier.keys() <= later.keys())
        for key, end in later.items():
            diff = end - earlier.get(key, 0)
            require(diff >= 0)
            if diff:
                notices[key] = diff
        events[role] = notices
    health = {
        role: {
            k: delta(pre["health"][role][k], post["health"][role][k], 3) for k in TYPES
        }
        for role in "XY"
    }
    logs = {
        role: {
            k: post["logs"][role][k] - pre["logs"][role][k]
            for k in ("lines", "error_lines")
        }
        for role in "XY"
    }
    queue = None
    if config["shaped"]:
        queue = {k: post["queue"][k] - pre["queue"][k] for k in ("packets", "drops")}
    else:
        require(pre["queue"] is post["queue"] is None)
    return {
        "cpu": cpu,
        "health": health,
        "queue": queue,
        "events": events,
        "logs": logs,
    }


def numeric(x):
    return type(x) is int and 0 <= x < 2**53


def audit(row):
    require(row.keys() == {"index", "cpu", "health", "queue", "events", "logs", "rows"})
    config = rpc.scene(row["index"])
    require(row["cpu"].keys() == row["events"].keys() == set(ROLES))
    require(row["health"].keys() == row["logs"].keys() == set("XY"))
    for role in ROLES:
        cpu = row["cpu"][role]
        low = role == config["limited"]
        expected = (
            {"client": 1000}
            if role in "AB"
            else {"server": 20 if low else 200, "relay": 1000}
        )
        expected["parent"] = sum(expected.values())
        require(cpu.keys() == expected.keys())
        for name, limit in expected.items():
            sample = cpu[name]
            require(
                len(sample) == 6
                and all(map(numeric, sample))
                and sample[:2] == [100 * limit, 100000]
                and sample[2] <= sample[3]
            )
        events = row["events"][role]
        require(
            set(events)
            <= {
                f"{kind}{part}"
                for kind in ("Unhealthy", "BackOff", "Killing", "other")
                for part in ("", "Ready", "Live")
            }
        )
        require(all(map(numeric, events.values())))
    for role in "XY":
        log = row["logs"][role]
        require(
            log.keys() == {"lines", "error_lines"}
            and all(map(numeric, log.values()))
            and log["error_lines"] <= log["lines"]
        )
        outcomes = row["health"][role]
        require(outcomes.keys() == set(TYPES))
        for counters in outcomes.values():
            require(len(counters) == 3 and all(map(numeric, counters)))
    queue = row["queue"]
    if config["shaped"]:
        require(
            queue.keys() == {"packets", "drops"} and all(map(numeric, queue.values()))
        )
    else:
        require(queue is None)
    result = rpc.check(row["index"], row["rows"])
    result["probes_sampled"] = all(
        sum(counts) > 0
        for values in row["health"].values()
        for counts in values.values()
    )
    result["eligible"] &= result["probes_sampled"]
    result["eligible"] &= queue is None or queue["packets"] > 0 and queue["drops"] == 0
    return result


def verify_span(records, common, last):
    # The end marker uses the server's clock. Only compare across processes
    # when they share one verified monotonic clock.
    for client in "AB":
        rows = records[client]
        (done,) = (r[-1] for r in rows if r[0] == "done")
        require(
            type(done) is int and done >= max(r[-2] for r in rows if r[0] == "client")
        )
        if common:
            require(last >= done)


def export(folder, index):
    path = Path(folder)
    log = (path / "progress").read_text(encoding="utf8").splitlines()
    require(
        log[-3].endswith(" finished")
        and " removed " in log[-2]
        and log[-1].endswith(" original identity intact")
    )
    config = rpc.scene(index)
    require(log[0].endswith(f" created {index}"))
    changes = [line.split(" delay ")[1] for line in log if " delay " in line]
    require(changes == (["True", "False"] if config["shaped"] else []))
    origin = h.get(path / "origin.json")
    data = h.get(path / "observations.json")
    rows = rpc.read(data, config["count"], origin)
    require(
        h.get(path / "readings.json") == rows
        and h.get(path / "check.json") == rpc.check(index, rows)
    )
    first, last = h.get(path / "begin.json"), h.get(path / "end.json")
    require(origin - first["at"] >= 2_000_000_000 and last["at"] > origin)
    verify_span(data, rows[0][8] is not None, last["at"])
    row = {"index": index, "rows": rows, **compare(index, first, last)}
    audit(row)
    return row


def combination(items, results, path):
    pair = {}
    for record, measured in zip(items, results, strict=True):
        config = rpc.scene(record["index"])
        if config["path"] != path or config["kind"] not in ("receiver", "joint"):
            continue
        edge = config["target"]
        n, d = record["cpu"][edge[1]]["server"][2:4]
        pair[config["kind"]] = (
            measured["eligible"] and d > 0,
            Fraction(n, d) if d else None,
            measured["metrics"][edge]["local"][1],
        )
    entry, joint = pair["receiver"], pair["joint"]
    valid = entry[0] and joint[0]
    growth = joint[1] - entry[1] if valid else None
    shift = joint[2] - entry[2]
    return {
        "throttle_increase": float(growth) if valid else None,
        "local_p95_increase_ns": shift,
        "covered": bool(valid and growth >= Fraction(1, 20) and shift >= 25 * rpc.MS),
    }


def summarize(items):
    require(type(items) is list and [x["index"] for x in items] == list(range(1, 11)))
    results = [audit(row) for row in items]
    effects = {
        path: combination(items, results, path) for path in ("currency", "catalog")
    }
    released = all(
        v["eligible"]
        for x, v in zip(items, results, strict=True)
        if rpc.scene(x["index"])["kind"] != "joint"
    )
    return {"cases": results, "effects": effects, "release": released}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--verify-private", type=Path, nargs=10)
    args = p.parse_args()
    raw = h.get(FILE)
    if args.verify_private:
        require(raw == [export(d, i + 1) for i, d in enumerate(args.verify_private)])
    print(h.encode(summarize(raw)))


if __name__ == "__main__":
    main()
