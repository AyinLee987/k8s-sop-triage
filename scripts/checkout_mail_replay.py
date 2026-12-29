"""Replay the five R172 windows offline. Private receipts certify dummy delivery."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median

from scripts import checkout_receiver_replay as receiver
from scripts.checkout_mail_receipts import ORDER, WATCH, require

FILE = receiver.FILE.with_name("CHECKOUT_MAIL.json")
timing = receiver.timing
live = receiver.live
PODS = receiver.PODS


def split(page):
    """Project the original eight readings for R166 without mutating the page."""
    require(type(page) is dict and type(page.get("values")) is dict)
    values = page["values"].copy()
    require(
        values.keys() == set(WATCH) and all(type(v) is dict for v in values.values())
    )
    mail = values.pop("E")
    require(
        {
            "uid": "E",
            "pod": PODS["E"],
            "namespace": "copy",
            "container": "server",
            "epoch": "1",
        }.items()
        <= mail.items()
    )
    return {**page, "values": values}, mail


def intervention(item, code):
    q = item["queue"]
    if code == "-":
        require(item["delay"] is None and q is None)
    else:
        require(
            item["delay"] == code
            and type(q) is dict
            and q.keys() == {"packets", "drops"}
            and all(receiver.old.natural(v) for v in q.values())
            and q["packets"] > 0
            and q["drops"] == 0
        )


def replay(data, *, partial=False):
    """Return all validated windows, irrespective of the observed probe speeds."""
    require(type(data) is dict and data.keys() == {"check", "windows", "confirmations"})
    check, windows, counts = data["check"], data["windows"], data["confirmations"]
    require(
        type(partial) is bool
        and type(windows) is list
        and 0 < len(windows) <= len(ORDER)
    )
    require(partial or len(windows) == len(ORDER))
    require(type(check) is dict and check.keys() == timing.TIMES)
    _, _, last = timing.measurements(check, 0, None)
    expected = [0, len(check["payload"][2])]
    previous = prior_mail = None
    views = []
    for i, item in enumerate(windows, 1):
        parsed, samples, last = timing.measurements(item, i, last)
        expected.append(expected[-1] + len(samples))
        before, first = split(item.get("before"))
        after, second = split(item.get("after"))
        projected = {**item, "before": before, "after": after}
        table = receiver.probes(projected, i, previous)
        table["E"] = live.compare(first, second, previous=prior_mail)
        start = samples[0][1]
        require(
            last - (start[2] - start[0]) <= (after["at"] - receiver.page(before)) * 1e9
        )
        intervention(item, ORDER[i - 1])
        view = {"stage": i, "max_late_ms": parsed["max_late_ms"], "physical": table}
        for lane in "AB":
            group = [
                sample
                for record, sample in zip(item["payload"][2], samples, strict=True)
                if record[0] >= 2 and record[1] == lane
            ]
            view[lane] = {
                "pre_payment": receiver.clock.bounds(
                    [receiver.clock.classify(*s) for s in group]
                ),
                "whole_ms": median(s[2] for s in group) / 1e6,
            }
        views.append(view)
        previous, prior_mail = after, second
    require(counts == expected and all(type(n) is int for n in counts))
    return views


def confirmation(path):
    proof = timing.read(path)
    require(
        type(proof) is dict
        and proof.keys() == {"dummy", "received"}
        and proof["dummy"] is True
    )
    return proof["received"]


def canonical(data):
    # Plain dict equality would accept e.g. valid=1 or failed=False.
    return json.dumps(data, sort_keys=True, allow_nan=False)


def redact(windows, namespace):
    """Bind private identities across all pages before replacing their labels."""
    epoch = windows[0]["before"]["at"]
    identities = {}
    for item in windows:
        for when in ("before", "after"):
            page = item[when]
            require(type(page["at"]) in (int, float) and page["at"] >= 0)
            page["at"] -= epoch
            require(
                type(page["values"]) is dict and page["values"].keys() == set(WATCH)
            )
            for side, sample in page["values"].items():
                require(type(sample) is dict and "epoch" in sample)
                live.validate(sample)
                require(
                    sample["namespace"] == namespace and sample["pod"] == PODS[side]
                )
                key = (sample["uid"], sample["epoch"])
                require(identities.setdefault(side, key) == key)
                sample.update(namespace="copy", uid=side, epoch="1")
    require(len({uid for uid, _ in identities.values()}) == len(WATCH))
    require(len({start for _, start in identities.values()}) == 1)


def export(folder: Path, upto=None):
    """Validate a completed run or a prefix ending at a closed window."""
    count = len(ORDER) if upto is None else upto
    require(type(count) is int and 1 <= count <= len(ORDER))
    if upto is None:
        log = (folder / "progress").read_text(encoding="utf8").splitlines()
        require(
            len(log) >= 3
            and log[-3].endswith(" finished")
            and " removed " in log[-2]
            and log[-1].endswith(" original identity intact")
        )
    counts = [confirmation(folder / "dummy.json")]
    counts.extend(confirmation(folder / f"dummy-{i}.json") for i in range(count + 1))
    check = timing.read(folder / "smoke.json")
    windows = [timing.read(folder / f"window-{i}.json") for i in range(1, count + 1)]
    # The collector already expresses wall times and markers relative to the smoke RPC.
    origin = check["clocks"][0][2] - check["clocks"][0][0]
    require(origin >= 0)
    for item in [check, *windows]:
        for tick in item["clocks"]:
            require(type(tick[2]) is int and type(tick[3]) is int)
            tick[2] -= origin
            tick[3] -= origin
    readings = [item.pop("readings") for item in windows]
    redact(windows, (folder / "name").read_text(encoding="utf8").strip())
    data = {"check": check, "windows": windows, "confirmations": counts}
    views = replay(data, partial=upto is not None)
    require(canonical(readings) == canonical([v["physical"] for v in views]))
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-private", type=Path)
    args = parser.parse_args()
    data = timing.read(FILE)
    views = replay(data)
    if args.verify_private:
        require(canonical(data) == canonical(export(args.verify_private)))
    print(receiver.h.encode({"confirmations": data["confirmations"], "windows": views}))


if __name__ == "__main__":
    main()
