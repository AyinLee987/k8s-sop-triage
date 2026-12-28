"""Estimate timing-only recommendations and compare them with private stream associations."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from itertools import permutations
from pathlib import Path

from . import recommendation_multiplex as rig
from .recommendation_multiplex import check

VIEWS = ("N", "F", "NF")
POLICIES = ("order", "compatible", "oracle")
STEPS = (1, 1000)


def load(path=rig.SAMPLE):
    with path.open(encoding="utf8") as fp:
        head = json.loads(next(fp))
        rows = [json.loads(line) for line in fp]
    check(
        head
        == {"revision": rig.upstream.REVISION, "grpc": "1.59.2", "protobuf": "4.25.0"}
    )
    return rows


def visible(row, view, tick):
    # Neither stream identities nor the intentionally tagged message size enter
    # the two anonymous tables made available to the policies.
    check(view in VIEWS and tick in STEPS)
    indices = {"N": [0, 1], "F": [2, 3], "NF": [0, 1, 2, 3]}[view]
    clients = [tuple(v // tick * tick for v in c["client"]) for c in row["clients"]]
    flows = [
        tuple(f["stamps"][j] // tick * tick for j in indices) for f in row["flows"]
    ]
    return clients, flows


def match(clients, flows, rule):
    check(len(clients) == len(flows) == 2)
    if rule == "order":
        # Ties do not justify an arbitrary assignment.
        if clients[0][1] == clients[1][1] or flows[0][1] == flows[1][1]:
            return []
        same = (clients[0][1] < clients[1][1]) == (flows[0][1] < flows[1][1])
        return [(0, 1) if same else (1, 0)]
    check(rule == "compatible")
    return [
        p
        for p in permutations(range(2))
        if all(
            clients[i][0] <= flows[j][0] <= flows[j][1] <= clients[i][1]
            for i, j in enumerate(p)
        )
    ]


def label(delta, error):
    if delta - error >= 100_000:
        return "S"
    if delta + error <= 40_000:
        return "F"
    if delta - error > 40_000 and delta + error < 100_000:
        return "G"
    return "?"


def diagnose(client, flow, view, tick):
    start, finish, marker = client
    a, b = flow[:2]
    uncertainty = tick - 1
    post = label(marker - finish, uncertainty)
    if not start <= a <= b <= finish <= marker:
        return "???" + post
    left = label(a - start + finish - b, 2 * uncertainty)
    right = label(b - a, uncertainty)
    if view == "NF":
        c, d = flow[2:]
        check(a <= c <= d <= b)
        return (
            left
            + label(c - a + b - d, 2 * uncertainty)
            + label(d - c, uncertainty)
            + post
        )
    if view == "N":
        return left + ("FF" if right == "F" else "??") + post
    if view == "F":
        return ("FF" if left == "F" else "??") + right + post
    raise ValueError("unknown view")


def agree(client, flows, options, view, tick):
    if not options:
        return "???" + label(client[2] - client[1], tick - 1)
    votes = [diagnose(client, flows[j], view, tick) for j in options]
    return "".join(
        chars[0] if len(set(chars)) == 1 else "?" for chars in zip(*votes, strict=True)
    )


def expected(row, c):
    settings, late, near, between = rig.settings(row["mode"])
    i = c["variant"]
    actual = [near, between, settings[i][0] + late[i], settings[i][1]]
    return "".join(label(v * 1000, 0) for v in actual)


def validate(row, assignment, index):
    check(all(row.get(k) == v for k, v in assignment.items()))
    check(len(row["clients"]) == len(row["flows"]) == 2)
    check({c["variant"] for c in row["clients"]} == {0, 1})
    ids = {4 * index + 1, 4 * index + 3}
    check(
        {c["stream"] for c in row["clients"]}
        == ids
        == {f["stream"] for f in row["flows"]}
    )
    check(
        all(
            type(x) is int and x > 0
            for c in row["clients"]
            for x in c["inside"] + c["client"]
        )
    )
    check(all(type(x) is int and x > 0 for f in row["flows"] for x in f["stamps"]))
    plan, late, _, _ = rig.settings(row["mode"])
    for c in row["clients"]:
        (f,) = [f for f in row["flows"] if f["stream"] == c["stream"]]
        a, b, c1, d = f["stamps"]
        start, finish, marker = c["client"]
        left, right, released = c["inside"]
        check(
            start <= a <= c1 <= left <= right <= released <= d <= b <= finish <= marker
        )
        i = c["variant"]
        check(
            right - left >= plan[i][0] * 1000 - 2000
            and released - right >= late[i] * 1000 - 2000
        )
        if assignment["phase"] == "calibration":
            check(finish - start <= 40_000)
    overlap = max(f["stamps"][0] for f in row["flows"]) < min(
        f["stamps"][1] for f in row["flows"]
    )
    return overlap


def measure(rows, tick, view, policy):
    out = []
    for idx, (row, assignment) in enumerate(zip(rows, rig.schedule(), strict=True)):
        overlap = validate(row, assignment, idx)
        if row["phase"] != "trial":
            continue
        clients, flows = visible(row, view, tick)
        flow_ids = [f["stream"] for f in row["flows"]]
        truth = tuple(flow_ids.index(c["stream"]) for c in row["clients"])
        pairs = [truth] if policy == "oracle" else match(clients, flows, policy)
        for i, c in enumerate(row["clients"]):
            options = {p[i] for p in pairs}
            result = agree(clients[i], flows, options, view, tick)
            reference = expected(row, c)
            # Match to the independently identified stream at full resolution.
            # An extra observed wait is not a false attribution by the estimator.
            observed = diagnose(c["client"], row["flows"][truth[i]]["stamps"], "NF", 1)
            status = (
                "unknown"
                if len(options) != 1
                else "correct"
                if truth[i] in options
                else "wrong"
            )
            out.append(
                {
                    "id": row["id"],
                    "mode": row["mode"],
                    "overlap": overlap,
                    "identity": status,
                    "predicted": result,
                    "expected": reference,
                    "measured": observed,
                }
            )
    return out


def summarize(results):
    counts = Counter(
        n=len(results),
        wrong=0,
        unknown=0,
        matched=0,
        full=0,
        extra=0,
        miss=0,
        gray=0,
        unresolved=0,
        nonoverlap=0,
    )
    for r in results:
        if not r["overlap"]:
            counts["nonoverlap"] += 1
            continue
        actual, pred = r["expected"], r["predicted"]
        counts["same_as_measured"] += pred == r["measured"]
        counts["plan_disagreement"] += r["measured"] != actual
        counts["extra_vs_measured"] += any(
            b == "S" and a != "S" for a, b in zip(r["measured"], pred, strict=True)
        )
        counts["matched" if r["identity"] == "correct" else r["identity"]] += 1
        counts["full"] += actual == pred
        counts["extra"] += any(
            b == "S" and a != "S" for a, b in zip(actual, pred, strict=True)
        )
        counts["miss"] += any(
            a == "S" and b != "S" for a, b in zip(actual, pred, strict=True)
        )
        counts["gray"] += any(a == b == "G" for a, b in zip(actual, pred, strict=True))
        counts["unresolved"] += "?" in pred
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", default=rig.SAMPLE, type=Path)
    rows = load(parser.parse_args().sample)
    for tick in STEPS:
        for view in VIEWS:
            for policy in POLICIES:
                print(tick, view, policy, summarize(measure(rows, tick, view, policy)))


if __name__ == "__main__":
    main()
