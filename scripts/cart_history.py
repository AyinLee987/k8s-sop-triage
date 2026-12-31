"""R427. Swap only neighbor durations on otherwise identical, unresolved tickets."""

import json
from copy import deepcopy
from random import Random
from statistics import median

from scripts import cart_log_plan as p

h, need = p.h, p.need
DOC = p.DOC.with_name("CART_HISTORY.json")
DIGEST = "f5cae8df8a8ef300a1e6d6119a0895e156419141be3eb2e6495ca26c98e89bf7"
SEED = 202701427
FOLDER = "carthistory427"
PAIRS = (("p017d", "p049"), ("p020d", "p052"), ("p097d", "p065"), ("p100d", "p068"))
ARMS = "FXN"
ROWS = "购物车完成日志"
VALUE = "处理毫秒"


def pages():
    plan = p.verified()
    src = p.cards(plan["inputs"])
    keys = {key for pair in PAIRS for key in pair}
    need(keys == {k for k, v in plan["inputs"].items() if not v["visible"][0]})
    out = {}
    for pair in PAIRS:
        for key, other in (pair, pair[::-1]):
            full = src[key, "all", 0]
            blank = src[key, "same", 0]
            swapped = deepcopy(full)
            need(
                len(full[ROWS]) == 7 and not blank[ROWS] and {**full, ROWS: []} == blank
            )
            for left, right in zip(
                swapped[ROWS], src[other, "all", 0][ROWS], strict=True
            ):
                need(left["HTTP"] == right["HTTP"] == 200)
                left[VALUE] = right[VALUE]
            out[key] = {"F": full, "X": swapped, "N": blank}
    return out


def check_clocks(folder):
    # Keep only sub-second margins. Absolute times and request ids stay private.
    a = p.source
    data = a.verified()
    need(a.archive(folder) == data)
    samples = [
        json.loads(line) for line in (folder / "client.jsonl").read_bytes().splitlines()
    ]
    done = [
        q["start"] + round(r["logged_ms"] * 1e6)
        for q, r in zip(samples, data["rows"], strict=True)
    ]
    cases = p.verified()["inputs"]
    gaps = {}
    for key, variants in pages().items():
        i = cases[key]["seq"] - 1
        need(i >= 8 and done[i - 1] < samples[i]["start"])
        gaps[key] = {}
        for arm in "FX":
            gaps[key][arm] = []
            for j, line in enumerate(variants[arm][ROWS], i - 7):
                margin = done[j] - done[j - 1] - round(line[VALUE] * 1e6)
                need(margin > 0)
                gaps[key][arm].append(margin)
    return gaps


def rule(page):
    times = [v[VALUE] for v in page[ROWS]]
    return ["inner" if n >= 100 else "outer" for n in (times[-1], median(times))]


def prepare():
    material = pages()
    prefs = {k: {a: rule(v[a]) for a in "FX"} for k, v in material.items()}
    rng = Random(SEED)
    jobs = []
    for rep in ("1", "2"):
        deck = [[k, a + rep] for a in ARMS for k in sorted(material)]
        rng.shuffle(deck)
        jobs.extend(deck)
    order = p.base.session.layout.numbered(jobs)
    prompts = {
        j: p.prompt(material[key][arm[0]], None) for j, (key, arm) in order.items()
    }
    stage = p.base.session.layout.Stage(
        p.MODEL, p.SHAPE, order, prompts, lambda _, v: p.mark(v)
    )
    return {
        "source": p.DIGEST,
        "seed": SEED,
        "version": p.base.VERSION,
        "jobs": order,
        "seal": stage.seal(),
        "rules": prefs,
    }, stage


def collect(folder):
    return {**prepare()[0], "margin_ns": check_clocks(folder)}


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST)
    brief, task = prepare()
    need(brief == {k: v for k, v in d.items() if k != "margin_ns"})
    need(d["margin_ns"].keys() == brief["rules"].keys())
    for key, variants in pages().items():
        values = d["margin_ns"][key]
        need(set(values) == set("FX") and all(len(row) == 7 for row in values.values()))
        for i in range(7):
            elapsed = [
                values[arm][i] + round(variants[arm][ROWS][i][VALUE] * 1e6)
                for arm in "FX"
            ]
            need(elapsed[0] == elapsed[1] and min(values[arm][i] for arm in "FX") > 0)
    return d, task


def play(root, run=False):
    plan, task = verified()
    return {"input": DIGEST, "part": p.base.launch(plan, task, root / FOLDER, run)}
