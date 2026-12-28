"""Project fixed service slots without treating review requests as confirmed causes."""

from __future__ import annotations

import argparse
import csv
import random
import re
import sys
from collections import Counter
from pathlib import Path

from scripts import label_handoff_trial as trial
from scripts.harness_session import digest
from scripts.p0_step_trial import seal

TARGET = {
    "FL02": "cartservice",
    "FL03": "redis-cart",
    "FL05": "checkoutservice",
    "FL06": "shippingservice",
    "FL07": "currencyservice",
    "FL09": "productcatalogservice",
    "FL10": "paymentservice",
}
OBJECT = re.compile(
    r"^boutique/[^/]+/([a-z]+service|redis-cart)(?=$|[- (（])", re.IGNORECASE
)
FIELDS = (
    "id",
    "case",
    "copy",
    "rep",
    "arm",
    "original",
    "confirm",
    "check",
    "actionable",
    "review",
    "hash",
)
PAPER = Path(__file__).resolve().parents[1] / "docs" / "HANDOFF_SHORTLIST.csv"


def original(report):
    out = []
    for r in report["root_causes"]:
        match = OBJECT.match(r["object"])
        if not match:
            raise ValueError("ambiguous original object")
        out.append(match.group(1).lower())
    return out


def collect(folder):
    docs = trial.materials()
    answers = trial.execute(folder)
    schedule = trial.schedule()
    tasks = []
    entries = []
    for n, slot in enumerate(trial.blind_slots(), 1):
        rep, i, copy, arm = schedule[slot]
        case = list(trial.SELECTED)[i]
        report = docs[i]["前班报告"]
        answer = answers[slot]["given"]
        if answer is None:
            raise ValueError("missing handoff")
        routes = {}
        for label, field in (("confirm", "confirmed"), ("check", "follow_up")):
            routes[label] = []
            for item in answer[field]:
                name = item["service"].lower().strip()
                if not re.fullmatch(r"[a-z][a-z0-9-]{0,50}", name):
                    raise ValueError("unknown service spelling")
                if name in routes[label]:
                    continue
                routes[label].append(name)
                if name == TARGET[case[:4]]:
                    tasks.append((n, item))
        entries.append(
            {
                "id": n,
                "case": case,
                "copy": int(copy),
                "rep": rep,
                "arm": arm,
                "original": "|".join(original(report)),
                "confirm": "|".join(routes["confirm"]),
                "check": "|".join(routes["check"]),
                "hash": digest(answer),
            }
        )
    if len({n for n, _ in tasks}) != len(tasks):
        raise ValueError("duplicate target in a single reply")
    random.Random(2026122845).shuffle(tasks)
    return entries, tasks


def pack(root, tasks, audit):
    if not audit:
        root.mkdir(parents=True, exist_ok=True)
    for first in range(0, len(tasks), 15):
        batch = [
            {"id": i + 1, "item": item}
            for i, (_, item) in enumerate(tasks[first : first + 15], first)
        ]
        seal(root / f"item-{first // 15 + 1}.json", batch, audit)
    seal(root / "order.json", {"digest": digest(tasks), "count": len(tasks)}, audit)


VIEWS = {
    "confirm": ("confirm",),
    "plus": ("confirm", "check"),
    "check": ("check",),
    "original": ("original",),
    "carry": ("original", "check"),
}


def routes(row, view, limit):
    if limit not in (1, 2):
        raise ValueError("expected one or two slots")
    seq = {}
    for key in VIEWS[view]:
        for name in row[key].split("|"):
            if name:
                seq.setdefault(name, key)
    return list(seq.items())[:limit]


def state(row, view, limit):
    target = TARGET[row["case"][:4]]
    choices = routes(row, view, limit)
    hits = dict(choices)
    previous = dict(routes(row, "original", limit))
    return Counter(
        n=1,
        slots=len(choices),
        hit=int(target in hits),
        empty=int(not choices),
        non_target=sum(name != target for name, _ in choices),
        wrong_first=int(bool(choices) and choices[0][0] != target),
        recovered=int(target in hits and target not in previous),
        lost=int(target not in hits and target in previous),
        assessed=int(target in hits and hits[target] != "original"),
        relevant=int(
            target in hits and hits[target] != "original" and row["actionable"] == "1"
        ),
    )


def totals(rows):
    summary = {}
    jobs = trial.schedule()
    for n, (r, slot) in enumerate(zip(rows, trial.blind_slots(), strict=True), 1):
        rep, i, copy, arm = jobs[slot]
        if set(r) != set(FIELDS) or (
            int(r["id"]),
            r["case"],
            int(r["copy"]),
            int(r["rep"]),
            r["arm"],
        ) != (n, list(trial.SELECTED)[i], int(copy), rep, arm):
            raise ValueError("mismatched result")
        if r["actionable"] not in ("-", "0", "1"):
            raise ValueError("invalid rating")
        target = TARGET[r["case"][:4]]
        if (
            target in dict(routes(r, "check", 2))
            or target in dict(routes(r, "confirm", 2))
        ) != (r["actionable"] != "-"):
            raise ValueError("missing or extraneous review")
        for limit in (1, 2):
            for view in VIEWS:
                summary.setdefault((int(copy), limit, view), Counter()).update(
                    state(r, view, limit)
                )
    return summary


def replay(root):
    entries, tasks = collect(root.parent / "label43")
    pack(root, tasks, True)
    annotations = {}
    with (root / "read.csv").open(encoding="utf-8-sig", newline="") as stream:
        for i, (line, task) in enumerate(
            zip(csv.reader(stream), tasks, strict=True), 1
        ):
            n, mark, why = line
            if int(n) != i or mark not in ("0", "1") or not why.strip():
                raise ValueError("unverified action label")
            annotations[task[0]] = (mark, n)
    for entry in entries:
        mark, n = annotations.get(entry["id"], ("-", "-"))
        yield dict(entry, actionable=mark, review=n)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path)
    cli.add_argument("--prepare", action="store_true")
    cli.add_argument("--csv", action="store_true")
    args = cli.parse_args()
    if args.prepare:
        if (
            not args.root
            or args.root.resolve().is_relative_to(Path(__file__).resolve().parents[1])
            or args.csv
        ):
            cli.error("provide private output folder")
        _, tasks = collect(args.root.parent / "label43")
        pack(args.root, tasks, False)
        return
    if args.root:
        rows = list(replay(args.root))
    else:
        with PAPER.open(encoding="utf8", newline="") as stream:
            rows = list(csv.DictReader(stream))
    stats = totals(rows)
    if args.csv:
        writer = csv.DictWriter(sys.stdout, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    else:
        print("copy slots view", *next(iter(stats.values())).keys())
        for k, counts in sorted(stats.items()):
            print(*k, *counts.values())


if __name__ == "__main__":
    main()
