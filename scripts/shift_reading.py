"""Frozen reading order and field checks for short shift handoffs."""

import csv
import json
import random
from pathlib import Path

from scripts import shift_note as n

FOCUS = {
    "FL04-r2": "K",
    "FL06-r1": "M",
    "FL07-r3": "R",
    "FL10-r1": "S",
    "FL10-r3": "T",
    "FL10-r2": "V",
    "FL03-r3": "Z",
}
FLAGS = ("fact", "check", "stop")
STANCES = {"risk", "open", "neutral", "omit", "mixed", "unclear"}
HEAD = (
    "trial",
    "run",
    "arm",
    "length",
    "a",
    "b",
    *(f"{s}_{f}" for s in ("a", "b") for f in FLAGS),
    "complete",
    "strong",
    "event",
    "tokens",
    "cached",
    "output",
    "seconds",
)


def materials(root, papers, trial):
    result = n.evaluate(root, papers, trial)
    if trial == 1:
        for k, v in papers.items():
            result[k, "copy"] = {
                "note": n.extract(v),
                "event": "",
                "tokens": 0,
                "cached": 0,
                "output": 0,
                "seconds": 0,
            }
    return result


def order(data, trial, reader):
    keys = sorted(k for k, v in data.items() if v and v["note"])
    random.Random(2026122994 + trial * 10 + "AB".index(reader)).shuffle(keys)
    return {f"{i:02}": k for i, k in enumerate(keys, 1)}


def packet(data, trial, reader):
    return [
        {"id": i, "focus": FOCUS[k], "text": data[k, arm]["note"]}
        for i, (k, arm) in order(data, trial, reader).items()
    ]


def pack(root, data, trial):
    for reader in "AB":
        folder = root / f"read{trial}" / reader
        folder.mkdir(parents=True)
        n.h.put(folder / "notes.json", packet(data, trial, reader))


def votes(root, data, trial, reader):
    folder = root / f"read{trial}" / reader
    if n.h.get(folder / "notes.json") != packet(data, trial, reader):
        raise ValueError("changed packets")
    mapping = order(data, trial, reader)
    out = {}
    for line in (folder / "votes.jsonl").read_text("utf-8-sig").splitlines():
        v = json.loads(line)
        key = mapping[v["id"]]
        if (
            key in out
            or v["stance"] not in STANCES
            or any(type(v[k]) is not bool for k in FLAGS)
        ):
            raise ValueError("bad vote")
        quote = v["quote"]
        needs_quote = (
            v["stance"] in {"risk", "open", "mixed"} or v["check"] or v["stop"]
        )
        if needs_quote and (
            not isinstance(quote, str)
            or not quote.strip()
            or quote not in data[key]["note"]
        ):
            raise ValueError("bad quote")
        out[key] = v
    if len(out) != len(mapping):
        raise ValueError("incomplete")
    return out


def verdict(a, b, length):
    clean = length <= 260 and all(v["stance"] == "open" and v["fact"] for v in [a, b])
    risky = all(v["stance"] in {"risk", "mixed"} for v in [a, b])
    return int(clean), int(risky)


def ledger(root, data, trial):
    a, b = [votes(root, data, trial, r) for r in "AB"]
    for (run, arm), d in sorted(data.items()):
        if not d:
            yield (trial, run, arm, 0, "missing", "missing", *(0,) * 8, "", 0, 0, 0, 0)
            continue
        length = len(d["note"])
        if not length:
            x = y = {"stance": "omit", "fact": False, "check": False, "stop": False}
        else:
            x, y = a[run, arm], b[run, arm]
        yield (
            trial,
            run,
            arm,
            length,
            x["stance"],
            y["stance"],
            *(int(v[f]) for v in (x, y) for f in FLAGS),
            *verdict(x, y, length),
            *(d[k] for k in ("event", "tokens", "cached", "output", "seconds")),
        )


def differences(rows):
    pairs = {(r[1], r[2]): r for r in rows if r[0] == 1}
    result = []
    for run in sorted(FOCUS.keys() - n.CONTROLS):
        x, y = pairs[run, "append"], pairs[run, "version"]
        if any(
            v[4] in {"missing", "unclear"} or v[4] != v[5] or v[6] != v[9]
            for v in (x, y)
        ):
            continue
        if x[12:14] != y[12:14]:
            result.append(run)
    return result


def write(path, rows):
    with Path(path).open("x", encoding="utf8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows([HEAD, *rows])
