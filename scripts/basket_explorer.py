"""Render a small, offline, stepped comparison from a validated loopback capture."""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.business.basket_capture import validated
from experiments.business.basket_cases import project
from experiments.business.basket_score import grade
from triage.basket_review import OPS, review, state
from triage.holmes_io import read_response
from triage.journey_evidence import common

_TEMPLATE = Path(__file__).with_suffix(".html")
_FIRST = ("http", "charge", "order")
_SCENES = (
    ("01 · 同款商品，调查一", 3, OPS, _FIRST, "visible"),
    ("02 · 同款商品，调查二", 1, OPS, _FIRST, "visible"),
    ("03 · 同价的另一款商品", 6, OPS, _FIRST, "visible"),
    ("04 · 需要回退两步", 3, ("http", "write", "order", "charge"), _FIRST, "visible"),
    ("05 · 跳转后的读取报错", 2, OPS, ("http", "charge"), "client"),
    ("06 · 写入记录缺失", 3, ("http", "order", "charge"), ("http", "order"), "guess"),
)


def _line(sources, rows):
    evidence = state(sources, rows)
    group = evidence.groups[0]
    op = rows[-1]["op"]
    value = rows[-1]["reply"]
    return {
        "op": op,
        "seen": value["hops"] if op == "http" else value[evidence.target],
        "candidates": group,
        "known": common(group),
        "need": evidence.cost().worst,
        "suggested": evidence.cost().next_op,
    }


def _scene(pool, label, index, sources, original, policy):
    task, pages, key = project(pool, pool[index], sources, random.Random(21613))
    rows = [{"op": op, "reply": pages[op]} for op in original]
    visible = state(sources, rows)
    guess = [visible.target, *common(visible.groups[0])]
    if policy == "client":
        guess[1:3] = ["POST", False]
    if policy == "guess":
        guess[2] = True
    trial = review(task["sources"], rows, guess, pages.__getitem__)
    change = trial["recovery"]
    after = rows[: change["keep"]] + change["added"]
    data = {
        "label": label,
        "menu": sources,
        "kept": change["keep"],
        "additional": len(change["added"]),
        "first": trial["diagnostic"]["first"],
        "risk": trial["diagnostic"]["lost_guarantee"],
    }
    for name, steps, answer in (("original", rows, guess), ("review", after, change["answer"])):
        metric = grade(key, steps, answer)
        data[name] = {
            "steps": [_line(sources, steps[: i + 1]) for i in range(len(steps))],
            "answer": answer[1:],
            "accepted": metric["accepted"],
        }
    if not data["review"]["accepted"]:
        raise ValueError("unverified replay")
    return data


def collect(capture):
    pool = validated(capture)
    return [_scene(pool, *scene) for scene in _SCENES]


def render(scenes):
    template = _TEMPLATE.read_text(encoding="utf8")
    marker = "<!--BASKETS-->"
    if template.count(marker) != 1:
        raise ValueError("invalid viewer template")
    body = json.dumps(scenes, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    return template.replace(marker, body.replace("<", r"\u003c"))


def build(capture, out):
    if out.suffix.lower() != ".html":
        raise ValueError("expected an HTML destination")
    scenes = collect(read_response(capture))
    page = render(scenes)
    with out.open("x", encoding="utf8", newline="\n") as stream:
        stream.write(page)
    return len(scenes)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--capture", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    print(f"{build(args.capture, args.out)} offline comparisons")


if __name__ == "__main__":
    main()
