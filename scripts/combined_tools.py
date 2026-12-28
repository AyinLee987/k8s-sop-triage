"""Read-only coverage audit for two different recommendations per closed handoff."""

import csv
import random
import sys
from pathlib import Path

from scripts import combined_handoff as d
from scripts import harness_session as h

CATEGORIES = (
    "absent",
    "wrong",
    "vague",
    "outside",
    "logs",
    "timing",
    "counts",
    "ready",
)
WHEN = ("none", "current", "incident", "matched", "request")
HEAD = (
    "session",
    "arm",
    "mode",
    "trial",
    "events",
    "topic",
    "a_start",
    "a_end",
    "a_time",
    "a_needs",
    "a_status",
    "b_start",
    "b_end",
    "b_time",
    "b_needs",
    "b_status",
    "overlap",
    "same",
    "before",
    "added",
    "after",
)


def material(sessions, reader):
    if sessions.keys() != d.design().keys() or not all(a for a, _ in sessions.values()):
        raise ValueError("incomplete cohort")
    slots = sorted(sessions)
    random.Random(2026123110 + "ab".index(reader)).shuffle(slots)
    return {
        f"{i:02}": (slot, sessions[slot][0]["versions"][-1])
        for i, slot in enumerate(slots, 1)
    }


def packet(index):
    return [{"id": k, "text": t} for k, (_, t) in index.items()]


def pack(path, sessions):
    for reader in "ab":
        folder = path / reader
        folder.mkdir(parents=True)
        h.put(folder / "notes.json", packet(material(sessions, reader)))


def _load(source, ids, length):
    rows = h.get(source)
    if not isinstance(rows, list) or len(rows) != len(ids) * 2:
        raise ValueError("wrong number of answers")
    out = {}
    for row in rows:
        if (
            not isinstance(row, list)
            or len(row) != length
            or not all(isinstance(x, str) for x in row)
            or row[0] not in ids
            or row[1] not in ("P", "R")
            or tuple(row[:2]) in out
            or not row[-1].strip()
        ):
            raise ValueError("unknown or missing item")
        out[tuple(row[:2])] = row[2:]
    return out


def read(path, sessions, reader):
    index = material(sessions, reader)
    base = path / reader
    if h.get(base / "notes.json") != packet(index):
        raise ValueError("changed handoffs")
    actions = _load(base / "actions.json", index, 5)
    votes = _load(base / "grades.json", index, 4)
    out = {}
    for key, (quote, when, fields) in actions.items():
        slot, text = index[key[0]]
        tag, _ = votes[key]
        topic = key[1]
        if (
            when not in WHEN
            or tag not in CATEGORIES
            or (when == "none") != (tag == "absent")
            or (tag == "absent") != (quote == "")
            or (tag == "counts" and (topic != "P" or when != "current"))
            or (quote and (not quote.strip() or text.count(quote) != 1))
        ):
            raise ValueError(f"inconsistent vote at {key}")
        lo = text.index(quote) if quote else -1
        out[slot, topic] = (
            lo,
            lo + len(quote) if quote else -1,
            when,
            h.digest(fields),
            tag,
        )
    return out


def shared(x, y):
    start, end, when, _, tag = x
    overlap = max(0, min(end, y[1]) - max(start, y[0]))
    # Require at least one common segment and a shared time scope; inspect all credited items.
    same = (overlap > 0 or tag == y[4] == "absent") and when == y[2] and tag == y[4]
    before = same and tag == "ready"
    added = same and tag == "counts"
    return overlap, int(same), int(before), int(added), int(before or added)


def rows(path, sessions):
    a, b = (read(path, sessions, r) for r in "ab")
    yield HEAD
    for slot, (mode, arm, trial) in d.design().items():
        for topic in "RP":
            x, y = a[slot, topic], b[slot, topic]
            yield (
                slot,
                arm,
                mode,
                trial,
                sessions[slot][1]["events"],
                topic,
                *x,
                *y,
                *shared(x, y),
            )


if __name__ == "__main__":
    base = Path(sys.argv[1])
    data = d.run(base / "double108")
    folder = base / "coverage110"
    if sys.argv[2:] == ["--prepare"]:
        pack(folder, data)
    else:
        csv.writer(sys.stdout, lineterminator="\n").writerows(rows(folder, data))
