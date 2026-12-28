"""Replay structured handoffs against the corresponding visible prefix only."""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

from scripts import rpc_handoff_trial as trial
from scripts.harness_session import digest
from triage.redecision import require

PUBLIC = Path(__file__).resolve().parents[1] / "docs" / "RPC_HANDOFF.csv"
UNDECIDED = trial.DIRECTION["unknown"]


def bucket(x):
    if x < 0:
        raise ValueError("negative interval")
    return True if x >= 100 else False if x <= 40 else None


def decision(pages):
    """A deterministic reference using just the visible durations and bounds."""
    if not 1 <= len(pages) <= 3:
        raise ValueError("bad prefix")
    a, o = pages[0]["A"], pages[0]["O"]
    outside = round(a - o, 3)
    inside, other = bucket(o), bucket(outside)
    areas = {
        (False, False): "无明显慢",
        (False, True): "外层外",
        (True, False): "外层内",
        (True, True): "内外都慢",
    }
    area = areas.get((inside, other), "待定")
    if len(pages) == 1:
        # A short sum of nonnegative terms bounds each of its constituents.
        direction = "neither" if other is False else "unknown"
        regions = ["O"] if inside else []
    else:
        times = [a, *[pages[1][k] for k in "NFD"], o, 0]
        regions = [
            name
            for index, name in enumerate(trial.LOCATION)
            if bucket(round(times[index] - times[index + 1], 3))
        ]
        key = (
            "本笔方向上下界"
            if len(pages) == 2
            else "同连接上一笔完成后可约束的本笔方向上下界"
        )
        pairs = pages[-1][key]
        direction = trial.bounds.direction(
            tuple(
                tuple(round(v * 1000) for v in pairs[name]) for name in ("请求", "响应")
            )
        )
    return {"area": area, "regions": regions, "middle": trial.DIRECTION[direction]}


def compare(expect, answer):
    if answer is None:
        return ("invalid",)
    errors = []
    for k in ("area", "middle"):
        if answer[k] != expect[k]:
            errors.append(("miss_" if answer[k] == UNDECIDED else "over_") + k)
    wanted, reported = set(expect["regions"]), set(answer["regions"])
    if wanted - reported:
        errors.append("miss_region")
    if reported - wanted:
        errors.append("over_region")
    if len(reported) != len(answer["regions"]):
        errors.append("duplicate")
    return tuple(errors)


def row(item, answer):
    step = answer["turn"]
    given = answer["given"]
    expect = decision(item["pages"][:step])
    errors = compare(expect, given)
    return {
        "sample": item["id"],
        "method": item["method"],
        "condition": item["mode"],
        "turn": step,
        "area": given["area"] if given else "",
        "regions": " ".join(given["regions"]) if given else "",
        "middle": given["middle"] if given else "",
        "priority": given["next_check"] if given else "",
        "state": "skip"
        if answer.get("skipped")
        else "invalid"
        if given is None
        else "valid",
        "flag": " ".join(errors),
        "note_id": digest(given["handoff"])[:12] if given else "",
    }


def build(root):
    items = trial.materials()
    answers = trial.execute(root, audit=True)
    return [
        row(items[answer["i"]], answer)
        for answer in sorted(answers, key=lambda a: (a["i"], a["turn"]))
    ]


def validate(rows):
    cases = trial.materials()
    require(len(rows) == len(cases) * 3)
    for i, case in enumerate(cases):
        missing = False
        for u in range(3):
            r = rows[3 * i + u]
            require(
                case["id"] == r["sample"]
                and case["method"] == r["method"]
                and case["mode"] == r["condition"]
                and int(r["turn"]) == u + 1
            )
            given = None
            require((r["state"] == "skip") == missing)
            if r["state"] == "valid":
                require(
                    r["priority"] in trial.NEXT
                    and r["middle"] in trial.DIRECTION.values()
                    and r["area"] in trial.AREA
                )
                require(
                    set(r["regions"].split()) <= set(trial.LOCATION)
                    and len(r["note_id"]) == 12
                )
                given = {
                    "area": r["area"],
                    "middle": r["middle"],
                    "regions": r["regions"].split(),
                }
            else:
                require(
                    r["state"] in ("skip", "invalid")
                    and not any(
                        r[k]
                        for k in ("area", "middle", "regions", "priority", "note_id")
                    )
                )
                missing = True
            expected = decision(case["pages"][: u + 1])
            require(" ".join(compare(expected, given)) == r["flag"])


def summarize(rows):
    validate(rows)
    stages = {}
    for turn in range(1, 4):
        selected = [r for r in rows if int(r["turn"]) == turn]
        stages[turn] = dict(Counter(r["flag"] or "exact" for r in selected))
    return stages


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--csv", action="store_true")
    args = parser.parse_args()
    if args.root:
        rows = build(args.root)
    else:
        with PUBLIC.open(encoding="utf8", newline="") as fp:
            rows = list(csv.DictReader(fp))
    stats = summarize(rows)
    if args.csv:
        writer = csv.DictWriter(
            sys.stdout, fieldnames=list(rows[0]), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    else:
        print(stats)


if __name__ == "__main__":
    main()
