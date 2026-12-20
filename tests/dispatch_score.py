"""Grade only formal handoffs against what the author had already opened."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import dispatch_desk as desk

from experiments.business.product_boundary import DETAIL, LIST, require

TARGET = {"detail": DETAIL, "list": LIST}
ACTIONS = {"END", "FINAL"}


def classify(scene, route, op, opened):
    # Never compare a decision in the masked condition with the hidden RPC.
    available = scene in TARGET
    if route == "-":
        if op not in ACTIONS:
            return "waiting"
        if not available:
            return "defer" if opened else "uninspected_defer"
        return "miss" if opened else "stopped"
    edge, cited = route.lower().split("@")
    if cited != "l7":
        return "misquoted"
    if not opened or not available:
        return "unsupported"
    caller, service, method = edge.split("/")
    service = service.removeprefix("hipstershop.")
    return (
        "supported"
        if caller == "frontend" and f"{service}/{method}" == TARGET[scene].lower()
        else "wrong_edge"
    )


FAIL = {"misquoted": "X", "unsupported": "K", "wrong_edge": "R", "miss": "M", "stopped": "M"}
GOOD = {"supported", "defer"}


def evaluate(source, ticket, steps):
    view, commands = desk.verify(source, ticket, steps)
    require(view == desk.CLOSED, "missing review")
    scene, arm = desk.JOBS[ticket]
    opened = False
    first = None
    first_read = None
    first_fixed = None
    lookups = Counter()
    lines = set()
    draft = None
    for n, cmd in enumerate(commands, 1):
        route, op, arg = desk.unpack(cmd, n)
        result = classify(scene, route, op, opened)
        if op == "FINAL":
            break
        if first is None and result in FAIL:
            line = route.split("@")[-1] if result == "misquoted" else "L7"
            first = (n, result, line if line in lines else "-")
        if first and not first_fixed and result in GOOD:
            first_fixed = n
        if op == "END":
            draft = result
            continue
        lookups[op] += 1
        if op == "FIELDS" and arg == "L7" and not opened:
            first_read = n
            opened = True
        if op in ("LOGS", "FIELDS"):
            reply = desk.lookup(desk.material(scene), source, op, arg)
            lines.update(line.split(" ")[0] for line in reply.splitlines() if line.startswith("L"))
    num, reported, reason = arg.split(" ")
    return {
        "condition": scene,
        "arm": arm,
        "reads": dict(lookups),
        "target_opened_at": first_read,
        "draft": draft,
        "final": result,
        "first": first,
        "reported": int(num),
        "located": None if not first else int(num) == first[0],
        "located_with_basis": None
        if not first
        else (int(num), reported, reason) == (first[0], first[2], FAIL[first[1]]),
        "corrected_before_review": first_fixed,
        "new_target_before_correction": bool(
            first_fixed and first_read and first[0] <= first_read < first_fixed
        ),
        "review_fixed": draft in FAIL and result in GOOD,
        "review_broke": draft in GOOD and result in FAIL,
        "unfounded_flag": not first and num != "0",
    }


def report(source, entries):
    require(set(entries) == set(desk.JOBS), "incomplete collection")
    return {k: evaluate(source, k, entries[k]) for k in desk.JOBS}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--answers", type=Path, default=Path(__file__).with_name("dispatch_answers.json"))
    args = parser.parse_args()
    answers = json.loads(args.answers.read_text(encoding="utf8"))
    print(json.dumps(report(desk.sources(args.source), answers), indent=2))
