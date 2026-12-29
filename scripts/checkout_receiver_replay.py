"""Offline R166 reconstruction. Workload identities are only verifiable on the private host."""

from __future__ import annotations

import argparse
from copy import deepcopy
from pathlib import Path
from statistics import median

from experiments.business import checkout_probe_client as client
from experiments.business.checkout_probe_pair import PODS
from scripts import checkout_clock_bounds as clock
from scripts import checkout_clock_trial as timing
from scripts import checkout_probe_replay as old
from scripts import checkout_receiver_choice as choice
from scripts import checkout_receiver_probe as live
from scripts import harness_session as h

FILE = timing.SOURCE.with_name("CHECKOUT_RECEIVER.json")
require = old.require
WATCH = live.WATCH


def page(p):
    require(type(p) is dict and p.keys() == {"at", "took", "values"})
    t, dt = p["at"], p["took"]
    require(
        all(type(x) in (float, int) and 0 <= x < 2**53 for x in (t, dt)) and t + dt > t
    )
    require(type(p["values"]) is dict and p["values"].keys() == set(WATCH))
    for key, s in p["values"].items():
        require(
            {
                "uid": key,
                "pod": PODS[key],
                "namespace": "copy",
                "container": "server",
                "epoch": "1",
            }.items()
            <= s.items()
        )
        live.validate(s)
    return t + dt


def probes(item, i, prev):
    require(
        item.keys()
        == {"before", "after", "queue", "stage", "delay", "completed", *timing.TIMES}
    )
    require(
        type(item["stage"]) is int and item["stage"] == i and item["completed"] is True
    )
    a, b = item["before"], item["after"]
    start = page(a)
    page(b)
    require(a["at"] == 0 if prev is None else a["at"] >= page(prev) + 20)
    # The collector sleeps until 75 s from the start of page A, not its end.
    require(b["at"] - a["at"] >= 75 - 1e-8)
    require((b["at"] - start) * 1e9 >= old.span_ns(item["payload"]))
    result = {}
    for key in WATCH:
        prior = prev["values"][key] if prev else None
        result[key] = live.compare(a["values"][key], b["values"][key], previous=prior)
    return result


def route(which, obs):
    require(which in ("A", "B"))
    out = {}
    for k in choice.ALL:
        source = {"D": which, "L": "L" if which == "A" else "M"}.get(k, k)
        out[k] = {q: obs[source][q] for q in ("count", "le", "le25")}
    return out


def replay(data, *, partial=False):
    require(type(data) is dict and data.keys() == {"check", "windows"})
    windows = data["windows"]
    require(type(windows) is list and 0 < len(windows) <= len(choice.ORDER))
    require(partial or len(windows) == len(choice.ORDER))
    smoke = data["check"]
    require(smoke.keys() == timing.TIMES)
    _, _, last = timing.measurements(smoke, 0, None)
    previous = None
    decisions = []
    views = []
    for i, item in enumerate(windows, 1):
        parsed, samples, last = timing.measurements(item, i, last)
        table = probes(item, i, previous)
        start = samples[0][1]
        require(
            last - start[2] + start[0]
            <= (item["after"]["at"] - page(item["before"])) * 1e9
        )
        row = {}
        view = {"stage": i, "max_late_ms": parsed["max_late_ms"], "physical": table}
        for lane in "AB":
            seq = [
                v
                for j, v in enumerate(samples)
                if j >= 2 and client.direction(i, j) == lane
            ]
            times = [v[2] for v in seq]
            row[lane] = choice.judge(times, route(lane, table))
            view[lane] = {
                "pre_payment": clock.bounds([clock.classify(*v) for v in seq]),
                "whole_ms": median(times) / 1e6,
            }
        decisions.append(row)
        views.append(view)
        previous = item["after"]

    # Intervention labels and queue values are used only after all choices.
    for item, code in zip(windows, choice.ORDER[: len(windows)], strict=True):
        q = item["queue"]
        require(item["delay"] == (code if code != "-" else None))
        if code == "-":
            require(q is None)
        else:
            require(
                type(q) is dict
                and q.keys() == {"packets", "drops"}
                and all(old.natural(v) for v in q.values())
                and q["packets"] > 0
                and q["drops"] == 0
            )
    return decisions, views, None if partial else choice.summarize(decisions)


def export(folder: Path, upto=None):
    """Read only private data. Dropping UTC origins preserves within-clock intervals."""
    count = len(choice.ORDER) if upto is None else upto
    require(type(count) is int and 1 <= count <= len(choice.ORDER))
    if upto is None:
        last = (folder / "progress").read_text(encoding="utf8").splitlines()
        require(
            last[-1].endswith(" original identity intact")
            and " removed " in last[-2]
            and last[-3].endswith(" finished")
        )
    check = timing.read(folder / "smoke.json")
    origin = check["clocks"][0][2] - check["clocks"][0][0]
    windows = [timing.read(folder / f"window-{i}.json") for i in range(1, count + 1)]
    for item in [check, *windows]:
        for tick in item["clocks"]:
            tick[2] -= origin
            tick[3] -= origin
    epoch = windows[0]["before"]["at"]
    original = windows[0]["before"]["values"]
    identities = {
        k: deepcopy(
            {n: v[n] for n in ("namespace", "pod", "uid", "container", "epoch")}
        )
        for k, v in original.items()
    }
    require(len({v["uid"] for v in identities.values()}) == len(WATCH))
    require(len({v["epoch"] for v in identities.values()}) == 1)
    require(len({v["namespace"] for v in identities.values()}) == 1)
    require((folder / "name").read_text().strip() == identities["A"]["namespace"])
    previous = None
    for item in windows:
        raw = item.pop("readings")
        require(
            raw
            == {
                side: live.compare(
                    item["before"]["values"][side],
                    item["after"]["values"][side],
                    previous=None if previous is None else previous[side],
                )
                for side in WATCH
            }
        )
        previous = deepcopy(item["after"]["values"])
        for when in ("before", "after"):
            p = item[when]
            p["at"] -= epoch
            for k, v in p["values"].items():
                require(identities[k].items() <= v.items() and v["pod"] == PODS[k])
                v.update(namespace="copy", uid=k, epoch="1")
    data = {"check": check, "windows": windows}
    replay(data, partial=upto is not None)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-private", type=Path)
    args = parser.parse_args()
    data = timing.read(FILE)
    if args.verify_private:
        require(data == export(args.verify_private))
    _, views, summary = replay(data)
    summary["pre_payment"] = [
        {k: view[k]["pre_payment"] for k in "AB"} for view in views
    ]
    print(h.encode(summary))
    if not summary["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
