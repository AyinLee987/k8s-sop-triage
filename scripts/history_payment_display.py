"""R209. Post-hoc display limits on archived reviews, with an independent historical omission."""

import argparse
from collections import Counter
from pathlib import Path

from scripts import history_payment_score as a

t, h, require = a.t, a.h, a.require
FILE = a.DOC.with_name("HOLMES_PAYMENT_DISPLAY.json")
SHIPPING = ("FL10-r3", 2)
MODES = ("all", "report", "position", "root", "two")


def select(seq, mode):
    require(mode in MODES)
    if mode == "all":
        return seq
    if mode == "report":
        return seq[:1]
    if mode == "position":
        return sorted(seq, key=lambda q: q[2][0])[:1]
    return [q for q in seq if q[1] < (1 if mode == "root" else 2)]


def check_old():
    x = t.x
    rows = h.get(x.old.ROOT / "HOLMES_TRANSFER.json")
    require(
        h.digest(rows)
        == "4a33d1d490248a05fc8c9b23fb4ba83f4307b178f2ad98b03857a9d0b7689a21"
    )
    require(x.old.reference()[SHIPPING][1:] == ("early", True))
    return [
        k
        for k, (s, _, _) in x.task.design().items()
        if s == SHIPPING[0]
        and any(
            part == "list" and n == 2 and kind == "past" and loc
            for part, n, loc, kind in rows[k]["alerts"]
        )
    ]


def compare(obj, checks):
    require(
        h.digest(obj)
        == "2d9aafe372b40f1dc7da3ac2e8211e0b816968f24e0a785ec66faa6005516924"
    )
    _, actions = a.evaluate(obj)
    require(not any(v["uncited"] for v in actions.values()))
    papers = t.x.task.archive()
    table = {mode: Counter() for mode in MODES}
    kinds = Counter()
    read = checks["read"]
    used = set()
    by_key = checks["keys"]
    jobs = t.plan()
    require(set(by_key) == {k for k, (s, _, _) in jobs.items() if s == SHIPPING[0]})
    for k, rec in obj["results"].items():
        s = jobs[k][0]
        require(not rec["issue"])
        if s == SHIPPING[0]:
            require(len(rec["marks"][1][1]) == len(by_key[k]))
        seq = []
        for n, (_, problems) in enumerate(rec["marks"], 1):
            for j, (loc, digest) in enumerate(problems):
                label = ""
                if (s, n) == SHIPPING:
                    code = by_key[k][j]
                    label = read[code]
                    require(label in ("rpc", "endpoint", "fraction", "history"))
                    kinds[label] += 1
                    used.add(code)
                if (s, n) == a.FOCUS:
                    label = obj["read"][digest]
                seq.append((n, j, loc, label))
        for mode, stats in table.items():
            visible = select(seq, mode)
            stats["reports"] += bool(visible)
            stats["alerts"] += len(visible)
            stats["characters"] += sum(b - u for _, _, (u, b), _ in visible)
            stats["true"] += sum(
                a.name(s, n) in ("payment", "currency", "cpu") for n, *_ in visible
            )
            flags = set()
            for n, _, loc, label in visible:
                if (s, n) == SHIPPING:
                    flags.add("ship_shown")
                    if label == "history":
                        flags.add("ship_hit")
                if (s, n) == a.FOCUS and a.exact(papers[s]["body"], loc):
                    flags.add("line")
                    if label == "freight":
                        flags.add("strict")
            for flag in flags:
                stats[flag] += 1
    require(read.keys() == used)
    return {"display": table, "shipping": kinds, "previous": check_old()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path)
    args = parser.parse_args()
    obj = h.get(a.DOC)
    checks = h.get(FILE)
    if args.runs:
        ledger, _ = a.archive(args.runs.resolve())
        require(a.project(ledger) == obj["results"])
        for k, keys in checks["keys"].items():
            require(keys == [digest[:16] for _, digest in ledger[k]["marks"][1][1]])
    print(h.encode(compare(obj, checks)))


if __name__ == "__main__":
    main()
