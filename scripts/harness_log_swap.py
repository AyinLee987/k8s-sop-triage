"""Same-case log substitution from the previously declared archive ablation."""

from __future__ import annotations

import argparse
import random
import sys
from itertools import product
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.harness_audit import verify_session
from scripts.harness_fixed import ACTION, draft
from scripts.harness_probe import cost, load_cases
from scripts.harness_session import call, digest, encode, get, put
from scripts.harness_transfer import locked, pairwise

CASE = "FL04-r2"
POLICIES = ("base", "first", "second")
LOGS = (8, 15, 24)
ORDER = ("log", "metrics")
CELLS = tuple(product(POLICIES, ORDER, LOGS))
PINS = [
    "fbba641d75b6a730cbf04d639e82c8b7e4d743778216a6df3bad34e2a81bc488",
    "3874c520bef4c614b37f4550ab4a7655ae01d8240569399ba4dd40690038b9a6",
]


def policies(parent):
    selected = {
        r["job"]["rep"]: r["patch"]
        for r in get(parent / "ablation/actions.json")
        if r["job"]["case"] == CASE and r["job"]["arm"] == "lib_split"
    }
    if [digest(selected[rep]) for rep in (1, 2)] != PINS:
        raise ValueError("instruction mismatch")
    return {"base": "", "first": selected[1], "second": selected[2]}


def allocation():
    rng = random.SystemRandom()
    return [list(cell) for _ in (1, 2) for cell in rng.sample(CELLS, len(CELLS))]


def classify(result, proof, log):
    move = result["move"]
    if type(move) is not int or not 0 <= move <= 3 or not result["reason"].strip():
        move = None
    name, text = result["issued"], result["quote"]
    ok = (
        type(name) is int
        and len(text.strip()) >= 8
        and any(x["issued"] == name and text in x["text"] for x in proof)
    )
    return {
        "move": move,
        "correct": move == 2,
        "quoted": ok,
        "joint": ok and move == 2,
        "log_quote": ok and name == log,
        "metric_quote": ok and name == 33,
    }


def execute(parent, *, audit=False):
    raw = load_cases([CASE])[CASE]
    patches = policies(parent)
    stage = parent / "logswap"
    plan = stage / "order.json"
    signature = digest([raw, patches])
    if not audit and not plan.exists():
        stage.mkdir(parents=True, exist_ok=False)
        put(plan, {"manifest": signature, "order": allocation()})
    spec = get(plan)
    order = spec["order"]
    if (
        spec["manifest"] != signature
        or len(order) != 36
        or any(sorted(map(tuple, order[i : i + 18])) != sorted(CELLS) for i in (0, 18))
    ):
        raise ValueError("invalid block order")

    def one(slot):
        policy, position, log = order[slot]
        sequence = [log, 33] if position == "log" else [33, log]
        msg, proof = draft(raw, sequence, patches[policy])
        if not all(len(x["text"]) < 12000 for x in proof):
            raise ValueError("unexpected truncation")
        msg = msg.replace("长度 8 至 120 个字符", "长度至少 8 个字符")
        worker = verify_session if audit else call
        session = worker(stage / f"s{slot:02}", msg, ACTION, fixed_read=True)
        return {
            "policy": policy,
            "position": position,
            "log": log,
            "rep": 1 + slot // 18,
            "slot": slot,
            "evidence": digest(proof),
            **classify(session["result"], proof, log),
            **cost(session),
        }

    out = []
    for offset in (0, 18):
        block = pairwise(one, range(offset, offset + 18))
        path = stage / f"block{1 + offset // 18}.json"
        if audit:
            if block != get(path):
                raise ValueError("changed actions")
        else:
            locked(path, block)
        out.extend(block)
    return out


def compare(rows):
    index = {(x["policy"], x["position"], x["log"], x["rep"]): x for x in rows}
    if len(index) != 36 or len(rows) != 36:
        raise ValueError("duplicate or missing decision")
    for order, log in product(ORDER, LOGS):
        if (
            len(
                {
                    index[p, order, log, r]["evidence"]
                    for p, r in product(POLICIES, (1, 2))
                }
            )
            != 1
        ):
            raise ValueError("evidence mismatch")
    table = {}
    for p, order in product(POLICIES, ORDER):
        moves = {log: [index[p, order, log, r]["move"] for r in (1, 2)] for log in LOGS}
        delta = moves[8].count(2) - moves[15].count(2)
        table[p, order] = {
            "moves": moves,
            "delta": delta if None not in moves[8] + moves[15] else None,
        }
    winners = []
    for sign in (2, -2):
        matches = sum(
            all(table[p, o]["delta"] == sign for o in ORDER) for p in POLICIES
        )
        if matches >= 2 and all(t["delta"] != -sign for t in table.values()):
            winners.append(8 if sign == 2 else 15)
    counts = {}
    for log in LOGS:
        sub = [r for r in rows if r["log"] == log]
        counts[log] = {
            k: sum(r[k] for r in sub)
            for k in ("correct", "quoted", "joint", "log_quote", "metric_quote")
        }
    return {
        "comparisons": {p + "_" + o: cell for (p, o), cell in table.items()},
        "winners": winners,
        "counts": counts,
        "cost": {
            k: round(sum(r[k] for r in rows), 2)
            for k in ("tokens", "output", "cached", "seconds")
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("run", "audit"))
    parser.add_argument("parent", type=Path)
    args = parser.parse_args()
    path = args.parent.resolve()
    if path.is_relative_to(Path(__file__).resolve().parents[1]):
        parser.error("keep private data outside the repository")
    if args.phase == "run":
        print(len(execute(path)), "sealed")
    else:
        print(encode(compare(execute(path, audit=True))))
