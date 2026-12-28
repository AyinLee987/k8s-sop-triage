"""Evaluate shared-prefix probe policies without interpreting ties using future outcomes."""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import sys
from functools import lru_cache
from pathlib import Path

from scripts import cross_probe_trial as study
from scripts.harness_session import get

PAGES = study.PROBES
ALL = study.ROOTS["scope"]


def parts(keys, read):
    return tuple(
        z
        for b in ("0", "1")
        if (z := "".join(k for k in keys if study.BITS[k][PAGES.index(read)] == b))
    )


def after(pages, read):
    return tuple(p for p in pages if p != read)


def value(keys, pages, left, action):
    """Max singleton count; break ties by *minimizing* total residual set sizes."""
    if action == "stop":
        return (int(len(keys) == 1), -(len(keys) ** 2))
    if left <= 0 or action not in pages:
        raise ValueError("illegal read")
    scores = [best(z, after(pages, action), left - 1) for z in parts(keys, action)]
    return tuple(map(sum, zip(*scores, strict=True)))


@lru_cache(None)
def best(keys, pages, left):
    moves = (*pages, "stop") if left else ("stop",)
    return max(value(keys, pages, left, action) for action in moves)


def possible(keys, pages, left, key):
    """A per-case oracle for descriptive hindsight only; never supplied to the policy."""
    if key not in keys:
        raise ValueError("incompatible truth")
    if len(keys) == 1:
        return True
    return left > 0 and any(
        possible(z, after(pages, p), left - 1, key)
        for p in pages
        for z in parts(keys, p)
        if key in z
    )


def fixed(sequence, *, adaptive=False):
    remaining = 0
    exact = 0
    reads = 0
    for key in ALL:
        keys = ALL
        for page in sequence:
            if adaptive and len(keys) == 1:
                break
            keys = next(z for z in parts(keys, page) if key in z)
            reads += 1
        exact += len(keys) == 1
        remaining += len(keys)
    return {"unique": exact, "mean": remaining / len(ALL), "reads": reads / len(ALL)}


def baselines():
    orders = [fixed(p) for p in itertools.permutations(PAGES, 2)]
    return {
        "best": best(ALL, PAGES, 2),
        "first": {p: value(ALL, PAGES, 2, p) for p in PAGES},
        "random": {k: sum(o[k] for o in orders) / len(orders) for k in orders[0]},
        "fixed": fixed(("AY", "BX")),
        "conditional_third": fixed(PAGES, adaptive=True),
    }


def score_node(row):
    keys = row["cases"]
    prior = row["history"]
    seen = [step["read"] for step in prior]
    group = row["group"]
    possible_keys = study.ROOTS[group]
    for step in prior:
        possible_keys = "".join(
            k
            for k in possible_keys
            if study.value(study.BITS[k], step["read"]) == step["observed"]
        )
    if not possible_keys or keys != possible_keys:
        raise ValueError("unavailable prefix")
    pages = tuple(p for p in PAGES if p not in seen)
    left = 2 - len(prior)
    before = best(keys, pages, left)
    answer = row["given"]
    action = answer["action"] if answer else "invalid"
    progress = value(keys, pages, left, action) if answer else None
    return {
        "order": row["order"] + 1,
        "group": group,
        "step": len(prior) + 1,
        "prefix": " ".join(
            x["read"] + ("+" if x["observed"] == "慢" else "-") for x in prior
        ),
        "consistent": keys,
        "said": answer["keep"] if answer else "invalid",
        "overclaim": int(answer["network"] == study.NET[0]) if answer else None,
        "action": action,
        "reachable": before[0],
        "after_choice": progress[0] if answer else None,
        "loss": before[0] - progress[0] if answer else None,
        "residual_loss": before[1] - progress[1]
        if answer and before[0] == progress[0]
        else None,
    }


def paths(nodes, order, group):
    output = []
    for key in study.ROOTS[group]:
        chain = sorted(
            [
                r
                for r in nodes
                if r["order"] == order
                and r["group"] == group
                and key in r["consistent"]
            ],
            key=lambda r: r["step"],
        )
        final = chain[-1]
        if [r["step"] for r in chain] != list(range(1, len(chain) + 1)) or final[
            "action"
        ] not in ("stop", "invalid"):
            raise ValueError("incomplete branch")
        loss = hindsight = wrong = None
        pages = PAGES
        for node in chain:
            if not loss and node["loss"]:
                loss = node["step"]
            if not wrong and node["said"] != node["consistent"]:
                wrong = node["step"]
            step = node["step"]
            left = 3 - step
            action = node["action"]
            if action == "invalid":
                continue
            keys = node["consistent"]
            before = possible(keys, pages, left, key)
            if action == "stop":
                remaining = len(keys) == 1
            else:
                pages = after(pages, action)
                reduced = next(z for z in parts(keys, action) if key in z)
                remaining = possible(reduced, pages, left - 1, key)
            if not hindsight and before and not remaining:
                hindsight = step
        output.append(
            {
                "key": key,
                "loss": loss,
                "missed": hindsight,
                "wrong": wrong,
                "exact": len(final["consistent"]) == 1,
                "residual": len(final["consistent"]),
                "reads": final["step"] - 1,
                "submitted": final["consistent"] == final["said"],
                "overclaim": any(x["overclaim"] for x in chain),
            }
        )
    return output


def analyze(rows):
    nodes = [score_node(r) for r in rows]
    _, count = study.inputs()
    weights = {k: count["scope", k] for k in ALL}
    groups = {}
    for order in range(1, len(study.ORDERS) + 1):
        main = paths(nodes, order, "scope")
        controls = [paths(nodes, order, g)[0] for g in ("healthy", "inside")]
        total_loss = sum(
            r["loss"] or 0
            for r in nodes
            if r["order"] == order and r["group"] == "scope"
        )
        if not any(r["action"] == "invalid" for r in nodes) and best(ALL, PAGES, 2)[
            0
        ] - total_loss != sum(r["exact"] for r in main):
            raise ValueError("capacity accounting mismatch")
        groups[order] = {
            "submitted": sum(r["submitted"] for r in main),
            "unique": sum(r["exact"] for r in main),
            "delivered": sum(r["exact"] and r["submitted"] for r in main),
            "unique_by_batch": sum(weights[r["key"]] for r in main if r["exact"]),
            "loss": total_loss,
            "hindsight_missed": [r["key"] for r in main if r["missed"]],
            "first_prefix_errors": [(r["key"], r["wrong"]) for r in main if r["wrong"]],
            "residual": sum(r["residual"] for r in main) / len(main),
            "reads": sum(r["reads"] for r in main) / len(main),
            "controls": sum(r["submitted"] and r["reads"] == 0 for r in controls),
        }
    return nodes, {
        "baselines": baselines(),
        "descriptive_batch_counts": weights,
        "runs": groups,
        "checked": len(nodes),
        "node_errors": sum(r["said"] != r["consistent"] for r in nodes),
        "overclaim": sum(r["overclaim"] or 0 for r in nodes),
        "invalid": sum(r["action"] == "invalid" for r in nodes),
    }


PUBLIC = Path(__file__).resolve().parents[1] / "docs" / "CROSS_PROBE_NODES.csv"


def replay(path=PUBLIC):
    """Reconstruct a policy from public actions and measurements, checking every derived cell."""
    archive, _ = study.inputs()
    with path.open(encoding="utf-8", newline="") as f:
        published = list(csv.DictReader(f))
    jobs = [
        (i, g, study.ROOTS[g], [])
        for i in range(len(study.ORDERS))
        for g in study.GROUP
    ]
    rows = []
    for _ in range(3):
        following = []
        for index, group, cases, history in jobs:
            if len(rows) >= len(published):
                raise ValueError("missing decision")
            entry = published[len(rows)]
            choice = None
            if entry["action"] != "invalid":
                _, shape = study.request(group, study.ORDERS[index], history)
                if (
                    entry["action"] not in shape["properties"]["action"]["enum"]
                    or entry["said"] not in study.KEEP
                ):
                    raise ValueError("impossible public action")
                choice = {
                    "keep": entry["said"],
                    "network": study.NET[0 if entry["overclaim"] == "1" else 1],
                    "action": entry["action"],
                }
            row = {
                "order": index,
                "group": group,
                "cases": cases,
                "history": history,
                "given": choice,
            }
            derived = {
                k: "" if v is None else str(v) for k, v in score_node(row).items()
            }
            if entry != derived:
                raise ValueError("inconsistent public record")
            rows.append(row)
            following.extend(
                (index, group, keys, h)
                for keys, h in study.split(group, cases, history, choice, archive)
            )
        jobs = following
    if jobs or len(rows) != len(published):
        raise ValueError("extra or unfinished decisions")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "root", nargs="?", type=Path, help="optional private session audit"
    )
    parser.add_argument("--csv", action="store_true")
    args = parser.parse_args()
    if args.root:
        audit = study.execute(args.root, "audit")
        rows = get(args.root / "tree.json")
    else:
        audit = {"archive": "public"}
        rows = replay()
    nodes, results = analyze(rows)
    if args.csv:
        table = csv.DictWriter(
            sys.stdout, fieldnames=list(nodes[0]), lineterminator="\n"
        )
        table.writeheader()
        table.writerows(nodes)
    else:
        print(json.dumps({**audit, **results}))


if __name__ == "__main__":
    main()
