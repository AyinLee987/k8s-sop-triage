"""Read both shuffled interpretations before checking where an explanation was added."""

from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter
from pathlib import Path

from scripts import history_progress as m

h, need = m.h, m.need
DOC = m.previous.DOC.with_name("HISTORY_PROGRESS.json")
DIGEST = "9d632353841c452be61050746febdf24870e7136744d8020b295dcfb44331839"


def consensus(marks, key):
    a, b = marks
    if a is None or b is None:
        return "missing"
    return a[key][0] if a[key][0] == b[key][0] else "conflict"


def valid(v):
    if v is None:
        return
    need(type(v) is dict and v.keys() == {"ad", "card", "service"})
    for k, row in v.items():
        need(
            type(row) is list
            and row
            and row[0] in (["N", "Y"] if k == "service" else m.CODES)
        )
        if row[0] == "N":
            need(len(row) == 1)
        else:
            need(
                len(row) == 3
                and all(type(n) is int for n in row[1:])
                and row[1] >= 0
                and row[2] >= 2
            )


def claims(notes, key):
    found = [i for i, v in enumerate(notes, 1) if v[key] == "M"]
    return {
        "first": found[0] if found else None,
        "next_query": bool(found and notes[found[0] - 1]["after"] > 0),
        "later_denial": any(x[key] == "Y" for x in notes[found[0] :])
        if found
        else None,
    }


def summarize(data):
    ps, rows = data["positions"], data["rows"]
    jobs = m.design(ps)
    need(rows.keys() == jobs.keys())
    cost = m.grade.prior.cost(rows)
    by_key = {}
    for k, (s, i, rep) in jobs.items():
        valid(rows[k]["marks"])
        by_key[s, i, rep] = rows[k]["marks"]
    labels = ("ad", "card", "service")
    counts = {k: Counter() for k in labels}
    all_notes = {}
    results = {}
    for s, clocks in sorted(ps.items()):
        notes = []
        for i, (past, future, uncertain) in enumerate(clocks, 1):
            need(all(type(v) is int and v >= 0 for v in (past, future, uncertain)))
            pair = [by_key[s, i, r] for r in (1, 2)]
            note = {"before": past, "after": future, "uncertain": uncertain}
            for k in labels:
                code = consensus(pair, k)
                note[k] = code
                counts[k][code] += 1
            notes.append(note)
        all_notes[s] = notes
        results[s] = {k: claims(notes, k) for k in ("ad", "card")}
    return {"cost": cost, "counts": counts, "claims": results, "notes": all_notes}


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return summarize(data)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path)
    args = p.parse_args()
    if args.root:
        need(m.execute(args.root.resolve()) == h.get(DOC))
    print(h.encode(check()))
