"""Release R169 counters with relative host brackets and independent RPC clocks."""

from __future__ import annotations

import argparse
from copy import deepcopy
from pathlib import Path

from scripts import checkout_resource_direct as direct
from scripts import harness_session as h

legacy = direct.resource
replica = legacy.replay
FILE = replica.FILE.with_name("CHECKOUT_RESOURCE.json")
require = direct.require
SEC = 1_000_000_000
MS = 1_000_000
WATCH = direct.WATCH


def relative(record, origin, baseline):
    """Drop machine uptime and lifetime CPU totals. Preserve inter-window continuity."""
    clean = deepcopy(record)
    for k in direct.TIMES:
        clean[k] -= origin
    for field in ("first", "last"):
        for k, p in clean[field].items():
            a, b, *values = p
            clean[field][k] = [
                a - origin,
                b - origin,
                *[v - w for v, w in zip(values, baseline[k][2:], strict=True)],
            ]
    return clean


def verify(host, window, previous):
    pages = direct.validate(host)
    require(host["stage"] == window["stage"])
    if previous is None:
        require(host["stable"] == 0)
        require(all(v[2:] == [0, 0, 0] for v in host["first"].values()))
    else:
        # Adjacent bookkeeping marks may share a tick when the next
        # control has no command to run. Actual reads stay strictly apart.
        require(previous["finish"] <= host["stable"])
        if previous["finish"] == host["stable"]:
            require(window["delay"] is None and window["queue"] is None)
        require(previous["last"][WATCH[-1]][1] < host["stable"])
        require(previous["finish"] < host["first"][WATCH[0]][0])
        for k in WATCH:
            _, _, a, b, c = previous["last"][k]
            _, _, x, y, z = host["first"][k]
            require(0 <= x - a <= y - b and z >= c)
    require(host["first"][WATCH[0]][0] >= host["stable"] + 20 * SEC)
    require(host["first"][WATCH[-1]][1] < host["launch"])
    require(host["last"][WATCH[0]][0] > host["removed"])
    require(host["last"][WATCH[-1]][1] < host["finish"])
    duration = host["succeeded"] - host["launch"]
    clocks = window["clocks"]
    duration_rpc = clocks[-1][3] + clocks[-1][5] - clocks[0][2] + clocks[0][0]
    require(duration >= max(duration_rpc, replica.old.span_ns(window["payload"])))
    return pages


def analyze(data, *, partial=False):
    require(data.keys() == {"orders", "resources", "probe_origin_ns", "wall_checked"})
    rows, views, decisions = replica.replay(data["orders"], partial=partial)
    epoch = data["probe_origin_ns"]
    require(type(epoch) is int and epoch > 0)
    previous = None
    pages = []
    shifts = []
    for host, window, conventional in zip(
        data["resources"], data["orders"]["windows"], data["wall_checked"], strict=True
    ):
        require(type(conventional) is bool)
        raw = legacy.drift(window)
        shifts.append(raw)
        if conventional:
            legacy.bounds(window)

        def t(p):
            return epoch + round(p["at"] * SEC)

        a, b = window["before"], window["after"]
        # time.monotonic() and monotonic_ns() on the collector share an origin.
        # 20 ms allows coarse-grained host timestamps, never machine-clock joins.
        require(host["first"][WATCH[-1]][1] <= t(a) + legacy.MARGIN)
        require(t(a) + round(a["took"] * SEC) <= host["launch"] + legacy.MARGIN)
        require(host["succeeded"] <= t(b) + legacy.MARGIN)
        require(t(b) + round(b["took"] * SEC) <= host["closed"] + legacy.MARGIN)
        pages.append(verify(host, window, previous))
        previous = host
    return (
        rows,
        views,
        pages,
        {"clock_ns": shifts, "v1": data["wall_checked"], "rule": decisions},
    )


def export(folder, upto=None):
    """Read private records only after the direct and cAdvisor prefixes have both closed."""
    orders = replica.export(folder, upto)
    n = len(orders["windows"])
    base = replica.timing.read(folder / "direct-1.json")
    t0 = base["stable"]
    start = replica.timing.read(folder / "window-1.json")["before"]
    origin = round(start["at"] * SEC) - t0
    seed = h.get(folder / "client-0.txt")["clocks"][0][1]
    ns = (folder / "name").read_text(encoding="utf8").strip()
    wall = []
    resources = []
    inventory = None
    for i in range(1, n + 1):
        window = replica.timing.read(folder / f"window-{i}.json")
        raw = replica.timing.read(folder / f"resource-{i}.json")
        live = replica.timing.read(folder / f"direct-{i}.json")
        client = replica.timing.read(folder / f"client-{i}.txt")
        for c in client["clocks"]:
            c[1] -= seed
            c[4] -= seed
        require(
            client["payload"] == window["payload"]
            and client["clocks"] == window["clocks"]
        )
        current = raw["start"][0]
        if inventory is None:
            inventory = current
        require(inventory == current)
        actual = direct.verify(ns, window, raw, live)
        pure = relative(live, t0, base["first"])
        require(direct.validate(pure) == actual)
        resources.append(pure)
        try:
            legacy.release(window, raw, seed)
        except ValueError:
            wall.append(False)
        else:
            wall.append(True)
    data = {
        "orders": orders,
        "resources": resources,
        "probe_origin_ns": origin,
        "wall_checked": wall,
    }
    analyze(data, partial=upto is not None)
    return data


def overview(data, *, partial=False):
    _, _, pages, result = analyze(data, partial=partial)
    observations = [row[k] for row in pages for k in WATCH]
    return {
        "n": len(pages),
        "valid": len(observations),
        "min_periods": min(p["periods"] for p in observations),
        "nonzero": sum(p["hits"] > 0 for p in observations),
        "span_ms": [
            min(p["span_ns"][0] for p in observations) // MS,
            (max(p["span_ns"][1] for p in observations) + MS - 1) // MS,
        ],
        "drift_ms": [round(x / MS, 2) for x in result["clock_ns"]],
        "v1": sum(result["v1"]),
        "tied_control_start": [
            b["stage"]
            for a, b in zip(data["resources"][:-1], data["resources"][1:], strict=True)
            if a["finish"] == b["stable"]
        ],
        "decisions": {}
        if partial
        else {k: result["rule"][k]["correct"] for k in replica.choice.POLICIES},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-private", type=Path)
    args = parser.parse_args()
    data = replica.timing.read(FILE)
    if args.verify_private:
        require(export(args.verify_private) == data)
    print(h.encode(overview(data)))


if __name__ == "__main__":
    main()
