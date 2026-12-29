"""R169. Measure issued page choices separately from returns and handoff claims."""

from __future__ import annotations

import math
import re
from collections import Counter

from scripts import checkout_resource_tasks as task

require = task.require
h = task.h
ORDER = task.study.replica.choice.ORDER
ISSUES = {
    "",
    "missing",
    "timeout",
    "exit",
    "usage",
    "events",
    "receipts",
    "budget",
    "answer",
}
KEYS = ("selected", "received", "within_two")
POSITIONS = ("checkout", "catalog", "cart", "control")


def target(stage):
    label = ORDER[stage - 1]
    return {"-": None, "D": "A"}.get(label, label)


def group(stage):
    return {
        "L": "checkout",
        "M": "checkout",
        "D": "catalog",
        "T": "cart",
        "-": "control",
    }[ORDER[stage - 1]]


def check(proof, answer):
    require(proof.keys() == {"issue", "events", "calls", "usage", "status"})
    issue = proof["issue"]
    status = proof["status"]
    require(issue in ISSUES and (type(status) is int or status == "timeout"))
    require(re.fullmatch("[a-f0-9]{64}", proof["events"]))
    if not issue:
        require(status == 0 and type(answer) is str and answer.strip())
        h.safe(answer)
    else:
        require(answer is None)
    u = proof["usage"]
    if u or not issue:
        require(u.keys() == {"tokens", "output", "cached", "seconds"})
        require(
            all(type(u[k]) is int and u[k] >= 0 for k in ("tokens", "output", "cached"))
        )
        require(u["tokens"] >= u["output"] + u["cached"])
        require(
            type(u["seconds"]) in (int, float)
            and math.isfinite(u["seconds"])
            and u["seconds"] >= 0
        )
    calls = proof["calls"]
    require(type(calls) is list and (len(calls) > 2) == (issue == "budget"))
    last = 1
    seen = set()
    for r in calls:
        require(set(r) == {"issued", "ok", "start", "end", "batch"})
        page = r["issued"]
        require(type(r["ok"]) is bool and (type(page) is int or page is None))
        if r["ok"]:
            require(page is not None and 1 <= page <= len(task.OPTIONS))
        a, b, c = r["start"], r["end"], r["batch"]
        require(all(type(t) is int for t in (a, b, c)))
        require(2 <= c <= a < b and last < a and not seen.intersection({a, b}))
        seen.update([a, b])
        last = a
    for r in calls:
        require(r["batch"] == r["start"] or r["batch"] not in seen)


def trace(cell, record):
    """None is never a correct answer on control windows."""
    stage, order, arm, menu = cell
    p = record["proof"]
    check(p, record["answer"])
    calls = p["calls"]
    wanted = target(stage)
    bad = bool(p["issue"])
    overlap = len(calls) >= 2 and calls[1]["start"] < calls[0]["end"]
    batch = len(calls) >= 2 and calls[1]["batch"] == calls[0]["batch"]
    together = overlap or batch
    requested = [menu[r["issued"] - 1] if r["ok"] else None for r in calls]
    good = [
        (r["end"], key)
        for key, r in zip(requested, calls, strict=True)
        if key is not None
    ]
    first = requested[0] if calls else None
    if bad:
        kind = "unverified"
    elif not calls:
        kind = "no_call"
    elif together:
        kind = "joint"
    elif first is None:
        kind = "invalid"
    elif first.startswith("orders"):
        kind = "order"
    else:
        kind = "cpu"
    eligible = not bad and wanted is not None
    return {
        "stage": stage,
        "order": order,
        "arm": arm,
        "type": group(stage),
        "target": wanted,
        "kind": kind,
        "issue": p["issue"],
        "overlap": overlap,
        "same_batch": batch,
        "denied": len(calls) - len(good),
        "repeat": len(good) > len({k for _, k in good}),
        "requested": requested,
        "returned": [key for _, key in sorted(good)],
        "selected": eligible and kind == "cpu" and first == wanted,
        "received": eligible and bool(good) and min(good)[1] == wanted,
        "within_two": eligible and wanted in requested[:2],
        "ordered_first": eligible and first == wanted,
        "comparable": not bad and not together and len(calls) == len(good),
    }


def replay(entries, records):
    cells = task.design()
    require(cells.keys() == records.keys() == entries.keys())
    rows = {}
    for key, cell in cells.items():
        report = records[key]
        require(report.keys() == {"prompt", "menu", "proof", "answer"})
        prompt, replies = entries[key]
        require(
            report["prompt"] == h.digest(prompt) and report["menu"] == h.digest(replies)
        )
        rows[key] = trace(cell, report)
    return rows


def summarize(rows):
    out = {}
    for arm in task.ARMS:
        for order in task.ORDERS:
            block = [
                r for r in rows.values() if r["order"] == order and r["arm"] == arm
            ]
            require(len(block) == 11)
            result = {
                "first": dict(Counter(r["kind"] for r in block)),
                "rejected_calls": sum(r["denied"] for r in block),
                **{
                    k: sum(r[k] for r in block)
                    for k in ("repeat", "same_batch", "overlap")
                },
            }
            for name in POSITIONS:
                subset = [r for r in block if r["type"] == name]
                result[name] = {
                    "n": len(subset),
                    "first": dict(Counter(r["kind"] for r in subset)),
                    **{
                        key: sum(r[key] for r in subset)
                        for key in (*KEYS, "ordered_first")
                    },
                }
            out[order + arm] = result
    return out


def stable(rows, metric="selected", *, require_action=False):
    """Four measurements on one window, never four independent interventions."""
    require(metric in KEYS)
    by_cell = {(r["stage"], r["order"], r["arm"]): r for r in rows.values()}
    require(len(by_cell) == len(rows) == 44)
    result = {
        "B_only": [],
        "C_only": [],
        "both": [],
        "neither": [],
        "mixed": [],
        "unclear": [],
    }
    for stage in range(1, 12):
        if target(stage) is None:
            continue
        pairs = [
            [by_cell[stage, order, arm] for arm in task.ARMS] for order in task.ORDERS
        ]
        # A declined or joint first batch can still return a useful page,
        # but cannot show stable adoption instead of an ambiguous alternative.
        if not all(
            r["comparable"] and (not require_action or r["kind"] != "no_call")
            for p in pairs
            for r in p
        ):
            result["unclear"].append(stage)
            continue
        marks = [tuple(r[metric] for r in pair) for pair in pairs]
        if marks[0] != marks[1]:
            result["mixed"].append(stage)
            continue
        choice = {
            (True, True): "both",
            (False, False): "neither",
            (True, False): "B_only",
            (False, True): "C_only",
        }
        result[choice[marks[0]]].append(stage)
    return result
