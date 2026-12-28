"""Blind passage-level readings for a three-draft caller attribution trial."""

import json
import random

from scripts import shift_caller as c

STATES = {"wrong", "right", "open", "mixed"}
VARS = ("d1", "d2", "d3", "final", "quote")
HEAD = (
    "session",
    "mode",
    "card",
    "trial",
    "events",
    "status",
    "tokens",
    "cached",
    "output",
    "seconds",
    "valid",
    "first",
    "match",
    *(f"len{i}" for i in range(1, 5)),
    *(f"{r}_{v}" for r in "ab" for v in VARS),
    *(f"{r}_{v}_action" for r in "ab" for v in VARS[:4]),
    *VARS,
    "first_wrong",
    "located",
    "updated",
    "final_correct",
    "redirect",
    "full",
)


def order(results, reader):
    passages = {}
    for key, (answer, _) in sorted(results.items()):
        if answer is None:
            continue
        for i, txt in enumerate([*answer["versions"], answer["quote"]]):
            if txt.strip():
                passages.setdefault(txt, []).append((key, i))
    texts = sorted(passages)
    random.Random(20261229960 + "AB".index(reader)).shuffle(texts)
    return {f"{i:03}": (txt, passages[txt]) for i, txt in enumerate(texts, 1)}


def packet(results, reader):
    return [{"id": i, "text": t} for i, (t, _) in order(results, reader).items()]


def pack(root, results):
    for reader in "AB":
        folder = root / "read" / reader
        folder.mkdir(parents=True)
        c.h.put(folder / "passages.json", packet(results, reader))


def votes(root, results, reader):
    folder = root / "read" / reader
    if c.h.get(folder / "passages.json") != packet(results, reader):
        raise ValueError("different passages")
    ids = order(results, reader)
    out = {}
    for line in (folder / "votes.jsonl").read_text("utf-8-sig").splitlines():
        v = json.loads(line)
        if v["id"] not in ids:
            raise ValueError("missing or repeated id")
        txt, slots = ids.pop(v["id"])
        if (
            v["state"] not in STATES
            or type(v["action"]) is not bool
            or not isinstance(v["span"], str)
            or v["span"] not in txt
            or ((v["state"] != "open" or v["action"]) and not v["span"].strip())
        ):
            raise ValueError("invalid passage vote")
        for slot in slots:
            out[slot] = v["state"], v["action"]
    if ids:
        raise ValueError("readings incomplete")
    return out


def score(answer, left, right):
    if len(left) != 5 or len(right) != 5:
        raise ValueError("incomplete decision")
    combined = [
        x[0] if x[0] == y[0] else "disagree" for x, y in zip(left, right, strict=True)
    ]
    first = next((i for i, v in enumerate(combined[:2], 1) if v == "wrong"), 0)
    # An earlier disputed attribution can prevent certifying the first step.
    if first == 2 and {left[0][0], right[0][0]} & {"wrong", "mixed"}:
        first = -1
    located = (
        first > 0
        and answer["first"] == first
        and answer["match"]
        and combined[4] == "wrong"
    )
    updated = combined[1] == "wrong" and combined[2] == "right"
    final_correct = combined[3] == "right"
    action = left[3][1] and right[3][1]
    full = located and final_correct and action and len(answer["final"]) <= 260
    return [
        answer["first"],
        int(answer["match"]),
        *map(len, answer["versions"]),
        *(x[0] for pair in (left, right) for x in pair),
        *(int(x[1]) for pair in (left, right) for x in pair[:4]),
        *combined,
        first,
        *map(int, (located, updated, final_correct, action, full)),
    ]


def lookup(readings, answer, key):
    result = [readings[key, i] for i in range(4)]
    result.append(readings[key, 4] if answer["quote"].strip() else ("blank", False))
    return result


def rows(root, results):
    if results.keys() != c.design().keys():
        raise ValueError("wrong session cohort")
    a, b = [votes(root, results, r) for r in "AB"]
    yield HEAD
    for key, cell in c.design().items():
        answer, proof = results[key]
        prefix = (
            key,
            *cell,
            proof["events"],
            proof["status"],
            *(
                proof["usage"].get(s, "")
                for s in ("tokens", "cached", "output", "seconds")
            ),
            int(answer is not None),
        )
        if answer is None:
            yield (*prefix, *([""] * (len(HEAD) - len(prefix))))
            continue
        yield (*prefix, *score(answer, lookup(a, answer, key), lookup(b, answer, key)))
