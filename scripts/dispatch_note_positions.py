"""Compare the same on-call reminder in two delivery contexts on fixed counts."""

import argparse
import csv
import random
import sys
from pathlib import Path

from scripts import dispatch_note_check as check
from scripts import dispatch_note_run as run
from triage import dispatch_note_reader as reader

TABLE = Path(__file__).resolve().parents[1] / "docs" / "DISPATCH_NOTE_COUNTS.csv"
JOBS = (("checkout", "BC"), ("product", "CB"), ("checkout", "CB"), ("product", "BC"))


def jobs():
    return {
        str(2 * i + j): (task, arm)
        for i, (task, pair) in enumerate(JOBS)
        for j, arm in enumerate(pair, 1)
    }


def preface(arm):
    return (
        "首次查询取得数据后适用以下交接约定。\n" + reader.PROMPT + "\n"
        if arm == "C"
        else ""
    )


def execute(root):
    root.mkdir(parents=True)
    (root / "counts.csv").write_bytes(TABLE.read_bytes())
    for key, (task, arm) in jobs().items():
        run.execute(root, key, task, arm == "B", preface=preface(arm))


def audit(root):
    run.cap.require((root / "counts.csv").read_bytes() == TABLE.read_bytes())
    data = {}
    for key, (task, arm) in jobs().items():
        folder = root / key
        prompted = arm == "B"
        config = {"pages": run.pages(root, task), "prompted": prompted}
        text = preface(arm) + run.WORK.format(route=run.NAMES[task])
        summary = check.one(folder, task, prompted, config, text)
        receipts = reader._history(folder, config)
        seen = config["pages"][receipts[0]["arguments"]["period"]]
        note = receipts[1]["arguments"].get("handoff", "")
        data[key] = (summary, {"task": run.NAMES[task], "seen": seen, "note": note})
    return data


def deck(data, r):
    keys = [k for k, (summary, item) in data.items() if summary[10] and item["note"]]
    random.Random(2026123127 + "ab".index(r)).shuffle(keys)
    return {str(i): k for i, k in enumerate(keys, 1)}


def pack(root):
    data = audit(root)
    for r in "ab":
        d = root / r
        d.mkdir()
        run.h.put(d / "notes.json", {i: data[k][1] for i, k in deck(data, r).items()})


def emit(root):
    data = audit(root)
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow((*check.COLUMNS, "arm", "a", "b"))
    votes = {}
    for r in "ab":
        d = root / r
        keymap = deck(data, r)
        run.cap.require(
            run.h.get(d / "notes.json") == {i: data[k][1] for i, k in keymap.items()}
        )
        raw = run.h.get(d / "votes.json")
        run.cap.require(
            raw.keys() == keymap.keys()
            and all(v in ("X", "F", "D", "N") for v in raw.values())
        )
        votes[r] = {k: raw[i] for i, k in keymap.items()}
    for k, (summary, _) in data.items():
        writer.writerow((*summary, jobs()[k][1], *(votes[r].get(k, "-") for r in "ab")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("run", "pack", "report"))
    parser.add_argument("root", type=Path)
    opts = parser.parse_args()
    {"run": execute, "pack": pack, "report": emit}[opts.mode](opts.root)
