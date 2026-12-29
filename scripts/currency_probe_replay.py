"""R173. Replay paired currency calls, probe counts and enclosing CPU intervals."""

from __future__ import annotations

import argparse
from pathlib import Path

from experiments.business import currency_probe_client as client
from experiments.business import currency_probe_pair as pair
from scripts import checkout_receiver_probe as live
from scripts import currency_probe_analysis as scoring
from scripts import currency_probe_counts as cpu
from scripts import harness_session as h

require = cpu.require
ORDER = "-A-B-"
FILE = Path(__file__).resolve().parents[1] / "docs" / "CURRENCY_PROBE.json"


def interval(a, b):
    """A failed probe has a result but no duration sample."""
    for item in (a, b):
        live.validate(item)
    d = live.original._interval(live.plain(a), live.plain(b))
    d["le25"] = live.delta(a["le25"], b["le25"])
    live.validate(d)
    return {
        "n": d["count"],
        "slow25": d["count"] - d["le25"],
        "slow100": d["slow"],
        "failures": d["failed"],
        "unknown": d["unknown"],
    }


def step(batch, row, previous):
    """CPU pre/post reads must enclose both probe pages and the complete business load."""
    require(type(batch) is int and batch in pair.QUOTAS)
    require(
        row.keys()
        == {"stage", "delay", "queue", "cpu", "before", "after", "traffic", "quotas"}
    )
    require(row["quotas"].keys() == set("AB"))
    for side in "AB":
        require(h.encode(row["quotas"][side]) == h.encode(cpu.levels(batch, side)))
    i = row["stage"]
    require(
        type(i) is int
        and i == (1 if previous is None else previous["stage"] + 1)
        and 1 <= i <= len(ORDER)
    )
    code = ORDER[i - 1]
    q = row["queue"]
    if code == "-":
        require(row["delay"] is None and q is None)
    else:
        require(row["delay"] == code and q.keys() == {"packets", "drops"})
        require(
            all(type(x) is int for x in q.values())
            and q["packets"] > 0
            and q["drops"] == 0
        )
    cpu_pages = row["cpu"]
    require(cpu_pages.keys() == {"first", "last", "stable", "launch", "done", "end"})
    start, launch, done, end = [
        cpu_pages[f] for f in ("stable", "launch", "done", "end")
    ]
    require(all(type(t) is int and 0 <= t < 2**53 for t in (start, launch, done, end)))
    if previous:
        require(previous["cpu"]["end"] <= start)
    for page in ("before", "after"):
        item = row[page]
        require(
            item.keys() == {"start", "end", "values"}
            and item["values"].keys() == set("AB")
        )
        require(all(type(item[k]) is int for k in ("start", "end")))
        require(0 < item["end"] - item["start"] < 5 * 10**9)
    b, a = row["before"], row["after"]
    require(
        start + 20 * 10**9
        <= b["start"]
        < b["end"]
        <= launch
        < done
        <= a["start"]
        < a["end"]
        < end
    )
    require(75 * 10**9 <= a["start"] - b["start"] < 80 * 10**9)
    require(done - launch >= 58 * 10**9)
    for field, left, right in (("first", start, b["start"]), ("last", a["end"], end)):
        table = cpu_pages[field]
        require(table.keys() == set("AB"))
        for side in "AB":
            x, y, hits, periods, usage = table[side]
            require(
                all(
                    type(t) is int and 0 <= t < 2**53
                    for t in (x, y, hits, periods, usage)
                )
            )
            require(left <= x < y <= right and hits <= periods)
            left = y

    traffic = client.analyze(row["traffic"])
    require(
        all(
            launch + (v[1] - 1) * client.PERIOD + v[4] + v[3] <= done
            for v in row["traffic"]
            if v[1]
        )
    )
    observations = {"stage": i, "delay": row["delay"]}
    for side in "AB":
        begin = b["values"][side]
        finish = a["values"][side]
        require(begin["pod"] == pair.PODS[side] and begin["container"] == "server")
        if previous:
            interval(previous["after"]["values"][side], begin)
        measured = interval(begin, finish)
        start_counts = cpu_pages["first"][side][2:]
        if previous:
            before = previous["cpu"]["last"][side][2:]
            delta_counts(before, start_counts)
        hits, periods, _ = delta_counts(start_counts, cpu_pages["last"][side][2:])
        require(periods > 0)
        observations[side] = dict(
            quota_m=pair.QUOTAS[batch][side],
            hits=hits,
            periods=periods,
            probe=measured,
            **traffic[side],
        )
    return observations


def delta_counts(start, finish):
    hits, periods, usage = [v - u for u, v in zip(start, finish, strict=True)]
    require(0 <= hits <= periods and usage >= 0)
    return hits, periods, usage


def replay(batch, rows):
    require(type(rows) is list and len(rows) == len(ORDER))
    points = []
    previous = None
    for row in rows:
        for side in "AB":
            begin = row["before"]["values"][side]
            require(
                begin["namespace"] == "copy"
                and begin["uid"] == side
                and begin["epoch"] == "1"
            )
        points.append(step(batch, row, previous))
        previous = row
    return scoring.analyze(batch, points)


def verify(ns, batch, row, raw):
    require(raw.keys() == {"start", "stop", "source"})
    require(raw["start"][0] == raw["stop"][0])
    require(cpu.paths(ns, batch, raw["start"]) == cpu.paths(ns, batch, raw["stop"]))
    for side, info in zip("AB", raw["start"][0], strict=True):
        for phase in ("before", "after"):
            reading = row[phase]["values"][side]
            require(
                reading["namespace"] == ns
                and reading["uid"] == info["uid"]
                and reading["pod"] == info["name"]
            )
        for phase in ("first", "last"):
            require(
                cpu.parse(batch, side, raw["source"][phase][side])
                == row["cpu"][phase][side][2:]
            )


def export(batch, folder):
    log = (folder / "progress").read_text(encoding="utf-8").splitlines()
    require(
        log[-3].endswith(" finished")
        and " removed " in log[-2]
        and log[-1].endswith(" original identity intact")
    )
    ns = (folder / "name").read_text(encoding="utf8").strip()
    rows = []
    inventory = None
    previous = None
    for i in range(1, 6):
        row = h.get(folder / f"window-{i}.json")
        raw = h.get(folder / f"resource-{i}.json")
        if inventory is None:
            inventory = raw["start"][0]
        require(raw["start"][0] == inventory)
        verify(ns, batch, row, raw)
        require(
            row["traffic"]
            == client.parse((folder / f"client-{i}.txt").read_text(encoding="utf8"))
        )
        step(batch, row, previous)
        rows.append(row)
        previous = row
    base = rows[0]["cpu"]["stable"]
    counters = {k: rows[0]["cpu"]["first"][k][2:] for k in "AB"}
    require(len({r["before"]["values"][s]["epoch"] for r in rows for s in "AB"}) == 1)
    for row in rows:
        item = row["cpu"]
        for field in ("stable", "launch", "done", "end"):
            item[field] -= base
        for phase in ("before", "after"):
            for field in ("start", "end"):
                row[phase][field] -= base
            for k, s in row[phase]["values"].items():
                s.update(uid=k, namespace="copy", epoch="1")
        for phase in ("first", "last"):
            for k, r in item[phase].items():
                r[0] -= base
                r[1] -= base
                r[2:] = delta_counts(counters[k], r[2:])
    replay(batch, rows)
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--verify-private", type=Path, nargs="+")
    args = p.parse_args()
    raw = h.get(FILE)
    require(type(raw) is list and 1 <= len(raw) <= 2)
    if args.verify_private:
        require(len(args.verify_private) == len(raw))
        for i, folder in enumerate(args.verify_private, 1):
            require(export(i, folder) == raw[i - 1])
    batches = [replay(i, x) for i, x in enumerate(raw, 1)]
    require(batches[0]["stop"] == (len(raw) == 1))
    decision = (
        scoring.combine(*batches)
        if len(batches) == 2
        else {"passed": False, "stop": True}
    )
    print(h.encode({"batches": batches, "decision": decision}))


if __name__ == "__main__":
    main()
