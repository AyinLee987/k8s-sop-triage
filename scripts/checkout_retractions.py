"""Replay the three post hoc questions with the original, sealed checkout handoffs."""

import csv
import json
import random
import sys
from pathlib import Path

from scripts import checkout_self_review as m
from scripts import checkout_self_scores as s

BEFORE = Path(__file__).resolve().parents[1] / "docs" / "CHECKOUT_SELF_REVIEW.csv"
TOPICS = ("quote", "shipping", "interval")
# Recorded before readers saw the drafts. The author's exact quotation must still match.
SELF = {
    "02": ("quote", 2, "期间有报价"),
    "03": ("shipping", 1, ".423879805才发货"),
    "09": ("shipping", 1, ".423880才发货"),
    "18": ("interval", 1, "耗时集中于此"),
}
HEAD = (
    "session",
    "topic",
    "visible",
    "a",
    "b",
    "state",
    "facts_a",
    "facts_b",
    "links_a",
    "links_b",
    "first",
    "reported",
    "overlap",
    "located",
    "review",
    "final",
    "final_link",
    "retained",
)


def deck(results, reader):
    versions = {}
    for key, (answer, _) in sorted(results.items()):
        for i, text in enumerate(answer["versions"], 1):
            versions.setdefault(text, []).append((key, i))
    strings = sorted(versions)
    random.Random(2026123121 + "ab".index(reader)).shuffle(strings)
    return {f"{i:02}": (t, versions[t]) for i, t in enumerate(strings, 1)}


def validate(item, text):
    if (
        set(item) != {"id", "states", "facts", "link", "quotes"}
        or not isinstance(item["states"], str)
        or not isinstance(item["facts"], str)
        or not isinstance(item["quotes"], list)
        or not len(item["states"]) == len(item["facts"]) == len(item["quotes"]) == 3
        or type(item["link"]) is not bool
        or set(item["states"]) - set("XAHFN")
        or set(item["facts"]) - set("01")
    ):
        raise ValueError("invalid reading")
    for state, q in zip(item["states"], item["quotes"], strict=True):
        if (
            not isinstance(q, str)
            or q not in text
            or (state == "N") != (q == "")
            or (q and not q.strip())
        ):
            raise ValueError("unbound reading")


def read(folder, results, reader):
    data = deck(results, reader)
    root = folder / "quotes121" / reader

    def lines(name):
        f = root / (name + ".jsonl")
        return [json.loads(l) for l in f.read_text(encoding="utf-8-sig").splitlines()]

    if lines("texts") != [{"id": n, "text": t} for n, (t, _) in data.items()]:
        raise ValueError("source changed")
    out = {}
    for item in lines("votes"):
        if item["id"] not in data:
            raise ValueError("unknown or repeated text")
        text, slots = data.pop(item["id"])
        validate(item, text)
        for slot in slots:
            out[slot] = item
    if data:
        raise ValueError("missing readings")
    return out


def earliest(status):
    for i, x in enumerate(status[:2], 1):
        if x in "A?":
            return -1
        if x == "X":
            return i
    return 0


def revision(a, b, fa, fb):
    if a == b == "X":
        return "over"
    if a in "AX" or b in "AX":
        return "unclear"
    if fa == fb == "1" and a in "HF" and b in "HF":
        return "kept"
    if fa == fb == "0":
        return "omitted" if a == b == "N" else "no_fact"
    return "unclear"


def rows(folder):
    root = folder / "audit103"
    results = m.run(root)
    with BEFORE.open(encoding="utf8", newline="") as f:
        if list(csv.reader(f)) != [
            list(map(str, row)) for row in s.rows(root, results)
        ]:
            raise ValueError("previous assessment changed")
    a, b = [read(folder, results, r) for r in "ab"]
    yield HEAD
    for key, (answer, _) in sorted(results.items()):
        notes = answer["issues"]
        if key in SELF:
            _, first, q = SELF[key]
            if (
                len(notes) != 1
                or notes[0]["first"] != first
                or notes[0]["quote"] != q
                or not notes[0]["exact"]
            ):
                raise ValueError("changed self-report")
        elif notes:
            raise ValueError("unknown self-report")
        start = 1 if m.design()[key][1] == "gap" else 2
        for j, name in enumerate(TOPICS):

            def sequence(source, field, j=j, key=key):
                return "".join(source[key, i][field][j] for i in range(1, 5))

            aa, bb = [sequence(src, "states") for src in (a, b)]
            fa, fb = [sequence(src, "facts") for src in (a, b)]
            links = [
                "".join(str(int(src[key, i]["link"])) for i in range(1, 5))
                for src in (a, b)
            ]
            state = "".join(
                "-" if i < start else left if left == right else "?"
                for i, (left, right) in enumerate(zip(aa, bb, strict=True), 1)
            )
            step = earliest(state)
            self_topic, claimed, quote = SELF.get(key, ("", 0, ""))
            reported = claimed if self_topic == name else 0
            overlap = reported > 0 and all(
                quote in src[key, reported]["quotes"][j] for src in (a, b)
            )
            located = overlap and reported == step
            review, final = (revision(aa[i], bb[i], fa[i], fb[i]) for i in (2, 3))
            linked = all(z[-1] == "1" for z in links)
            yield (
                key,
                name,
                start,
                aa,
                bb,
                state,
                fa,
                fb,
                *links,
                step,
                reported,
                int(overlap),
                int(located),
                review,
                final,
                int(linked),
                int(located and final == "kept"),
            )


if __name__ == "__main__":
    csv.writer(sys.stdout, lineterminator="\n").writerows(rows(Path(sys.argv[1])))
