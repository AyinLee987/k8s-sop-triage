"""Replay a handoff with the same draft and the same tools. Only two facts change."""

from __future__ import annotations

import json
import random

from triage.cumulative_peak import Peak, compare
from triage.holmes_io import parse_object
from triage.redecision import digest, require
from triage.sop_trial_gate import review

from . import currency_desk as desk

ARMS = ("repeat", "receipt")
SAMPLE = desk.SAMPLE.with_name("currency_receipt_trial.json")
_ORDER = """台架在同一个同步回调内依次读取归档基线、设定观察起点、启动本次情形。若为线程同步停顿，就在这个回调内立即停顿。两笔原请求均在设定起点后发出。"""
_TASK = """请独立复核上一班保留的解释集合 {original}。按记录判断，可以维持或修改。所有能用的材料都在这里。"""


def note(r):
    """The verified row comes from the two reads of early in one worker trial."""
    baseline = r["baseline"]
    # The scope here is a single invocation using a single fixture record.
    a = Peak("worker.early", "trial", baseline["ticks"], baseline["max"])
    b = Peak("worker.early", "trial", r["ticks"], r["early"])
    state = compare(a, b, uninterrupted=True)
    require(state is not None)
    growth = "有" if state.added else "没有"
    return f"归档补录。起点前该直方图的最大间隔为 {a.max_ms} 毫秒。与这次基线相比，读取时累计间隔数{growth}增加。"


def inputs():
    previous = parse_object(desk.SAMPLE.read_bytes())
    desk.project(previous)
    index = desk.assignment()
    return {index[d["id"]][0]: d for d in previous["runs"] if index[d["id"]][1] == "plain"}


def packet(i, arm, r, d):
    require(arm in ARMS and desk.assignment()[d["id"]] == (i, "plain"))
    m = desk.materials(i, "plain", r)
    prefix = m["start"].split("\n\n", 2)
    require(prefix[0] == desk._START)
    parts = [*prefix[:2], _ORDER]
    for k in d["actions"]:
        if k != "0":
            parts.append(m[k])
            if arm == "receipt" and desk.menu(i)[k] == "history":
                parts.append(note(r))
    return "\n\n".join([*parts, _TASK.format(original=d["kept"][1]), desk._FORMAT])


def assignment():
    rng = random.Random(1100)
    keys = rng.sample(range(10000, 100000), len(desk.CASES) * 2)
    pairs = [(i, a) for i in range(len(desk.CASES)) for a in ARMS]
    rng.shuffle(pairs)
    return dict(zip(keys, pairs, strict=True))


def prepare(folder):
    folder.mkdir(exist_ok=False)
    rows = desk.cases()
    original = inputs()
    for key, (i, arm) in assignment().items():
        content = packet(i, arm, rows[i], original[i])
        (folder / f"{key}.txt").write_text(content, encoding="utf8", newline="\n")


def summarize(data):
    require(type(data) is dict and set(data) == {"model", "effort", "runs"})
    require((data["model"], data["effort"]) == ("gpt-6.2-sol", "ultra"))
    rows = desk.cases()
    orig = inputs()
    remaining = assignment()
    require(type(data["runs"]) is list and len(data["runs"]) == len(remaining))
    scores = {}
    for d in data["runs"]:
        require(
            type(d) is dict
            and set(d) == {"id", "kept", "material"}
            and type(d["id"]) is int
            and d["id"] in remaining
        )
        i, a = remaining.pop(d["id"])
        require(d["material"] == digest(packet(i, a, rows[i], orig[i])))
        scores[i, a] = desk.decision(i, rows[i], orig[i]["actions"], d["kept"])
    require(not remaining)
    original = {
        i: desk.decision(i, rows[i], d["actions"], d["kept"][-1])["resolved"] for i, d in orig.items()
    }
    pairs = {str(i): tuple(scores[i, a]["resolved"] for a in ARMS) for i in original}
    gate = review({"0": pairs.pop("0")}, pairs)
    counts = {}
    for a in ARMS:
        resolved = {i: scores[i, a]["resolved"] for i in original}
        counts[a] = {
            "resolved": sum(resolved.values()),
            "missed": sum(scores[i, a]["missed"] for i in original),
            "gain": sum(resolved[i] and not original[i] for i in original),
            "loss": sum(original[i] and not resolved[i] for i in original),
        }
    eligible = gate["eligible_for_review"] and not (counts["receipt"]["missed"] or counts["receipt"]["loss"])
    return {"scores": counts, "gate": gate, "eligible_for_challenge": eligible}


if __name__ == "__main__":
    print(json.dumps(summarize(parse_object(SAMPLE.read_bytes())), sort_keys=True, indent=2))
