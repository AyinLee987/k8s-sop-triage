"""Blinded re-reading of two locked drafts. Never feed labels to the readers."""

import csv
import json
import random
from pathlib import Path

from scripts import shift_caller as caller
from scripts import shift_localization as old

ROOT = Path(__file__).resolve().parents[1]
HEAD = (
    "session",
    "old_first",
    "reported",
    "a1",
    "b1",
    "a2",
    "b2",
    "a_list1",
    "b_list1",
    "a_list2",
    "b_list2",
    "strict1",
    "strict2",
    "first",
    "linked1",
    "linked2",
    "linked_first",
)
IMPLICIT = {"phase", "number", "advice", "guess", "none"}
WHO = {"front", "rec", "other"}


def replay(work):
    paper = caller.notes.source(work / "reviews91", work / "edits92")["FL04-r2"]
    records = caller.run(work / "caller96", paper)
    with (ROOT / "docs/SHIFT_LOCALIZATION.csv").open(
        encoding="utf8", newline=""
    ) as stream:
        saved = list(csv.reader(stream))
    if [list(map(str, row)) for row in old.rows(work / "caller96", records)] != saved:
        raise ValueError("old scores or receipts changed")
    return records, {row[0]: dict(zip(saved[0], row, strict=True)) for row in saved[1:]}


def packet(records, reader):
    pairs = [(key, i) for key in sorted(records) for i in range(2)]
    random.Random(2026123119 + "ab".index(reader)).shuffle(pairs)
    return {
        f"{idx:02}": (k, i, records[k][0]["versions"][i])
        for idx, (k, i) in enumerate(pairs, 1)
    }


def encode(v, text):
    if set(v) != {"id", "state", "who", "quote", "list"} or v["list"] not in WHO | {
        "none",
        "unknown",
        "both",
    }:
        raise ValueError("fields")
    state, agent, q = v["state"], v["who"], v["quote"]
    if not isinstance(q, str) or q not in text or (state != "none" and not q.strip()):
        raise ValueError("not a contiguous quotation")
    if state in ("single", "cross") and agent in WHO:
        return state + "_" + agent
    if (state in IMPLICIT and agent == "unknown") or (
        state == "mixed" and agent == "both"
    ):
        return state
    raise ValueError("inconsistent claim")


def read(folder, batch):
    def lines(name):
        return [
            json.loads(s)
            for s in (folder / (name + ".jsonl"))
            .read_text(encoding="utf-8-sig")
            .splitlines()
        ]

    if lines("texts") != [{"id": n, "text": t} for n, (_, _, t) in batch.items()]:
        raise ValueError("changed passage")
    pending = batch.copy()
    data = {}
    for item in lines("votes"):
        if item["id"] not in pending:
            raise ValueError("unknown or repeated id")
        key, index, text = pending.pop(item["id"])
        data[key, index] = (encode(item, text), item["list"])
    if pending:
        raise ValueError("incomplete reading")
    return data


def judge(a, b, *, cross):
    if "mixed" in (a, b):
        return "?"
    target = {"single_rec", "cross_rec"} if cross else {"single_rec"}
    if (a in target) != (b in target):
        return "?"
    return "yes" if a in target else "no"


def earliest(states):
    if len(states) != 2:
        raise ValueError("expected two steps")
    for t, state in enumerate(states, 1):
        if state == "?":
            return -1
        if state == "yes":
            return t
        if state != "no":
            raise ValueError("unknown result")
    return 0


def summarize(work):
    records, original = replay(work)
    a, b = [read(work / "pair119" / r, packet(records, r)) for r in "ab"]
    yield HEAD
    for key, row in sorted(original.items()):
        votes = [m[key, i] for i in range(2) for m in (a, b)]
        detail = [v[0] for v in votes]
        lists = [v[1] for v in votes]
        scores = []
        for cross in (False, True):
            states = [judge(*detail[i : i + 2], cross=cross) for i in (0, 2)]
            scores.extend([*states, earliest(states)])
        yield (
            key,
            int(row["first_wrong"]),
            int(row["first"]),
            *detail,
            *lists,
            *scores,
        )


if __name__ == "__main__":
    import sys

    csv.writer(sys.stdout, lineterminator="\n").writerows(summarize(Path(sys.argv[1])))
