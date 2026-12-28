"""Prepare masked passage readings and score the two claims separately."""

import csv
import random
import sys
from collections import defaultdict

from scripts import checkout_self_review as task

STATES = frozenset("WRUOM")
POSITIONS = (
    "first_error",
    "self_reports",
    "step",
    "located",
    "reasoned",
    "corrected",
    "kept",
    "lost",
    "full",
    "false_alert",
)
HEAD = (
    "session",
    "arm",
    "early",
    "opinion",
    "trial",
    "events",
    "status",
    "tokens",
    "cached",
    "output",
    "seconds",
    "valid",
    "topic",
    "known_from",
    *(f"len{i}" for i in range(1, 5)),
    *(f"{k}_{v}" for k in ("a", "b", "agreed") for v in ("d1", "d2", "d3", "final")),
    *(f"{k}_adj{i}" for k in ("a", "b", "agreed") for i in range(1, 5)),
    "issues",
    *POSITIONS,
)


def deck(results, reader, notes=True):
    pieces = defaultdict(list)
    for key, (answer, _) in sorted(results.items()):
        if answer is None:
            continue
        if notes:
            for i, txt in enumerate(answer["versions"]):
                pieces[(txt,)].append((key, i))
        else:
            for i, obj in enumerate(answer["issues"]):
                pieces[(obj["quote"], obj["reason"])].append((key, i))
    variants = sorted(pieces)
    random.Random(20261231030 + 2 * "AB".index(reader) + int(notes)).shuffle(variants)
    return {
        f"{i:03}": (variant, pieces[variant]) for i, variant in enumerate(variants, 1)
    }


def packet(results, reader, notes):
    return [
        {"id": i, **({"text": u[0]} if notes else {"quote": u[0], "reason": u[1]})}
        for i, (u, _) in deck(results, reader, notes).items()
    ]


def pack(root, results):
    for reader in "AB":
        folder = root / "blind" / reader
        folder.mkdir(parents=True)
        for kind in ("notes", "issues"):
            task.h.put(
                folder / f"{kind}.json", packet(results, reader, kind == "notes")
            )


def ratings(root, results, reader, notes):
    kind = "notes" if notes else "issues"
    folder = root / "blind" / reader
    if task.h.get(folder / f"{kind}.json") != packet(results, reader, notes):
        raise ValueError("modified deck")
    pending = deck(results, reader, notes)
    choices = {}
    lines = (folder / f"{kind}.txt").read_text("utf-8-sig").splitlines()
    for line in lines:
        i, code = line.split()
        if i not in pending:
            raise ValueError("invalid or repeated item")
        if notes:
            if len(code) != 3 or not set(code[:2]) <= STATES or code[2] not in "01":
                raise ValueError("unknown passage classification")
        elif len(code) != 2 or not set(code) <= set("0123"):
            raise ValueError("unknown issue classification")
        for slot in pending.pop(i)[1]:
            choices[slot] = code
    if pending:
        raise ValueError("missing readings")
    return choices


def reconcile(left, right):
    return [x if x == y else "?" for x, y in zip(left, right, strict=True)]


def first_error(a, b, begin):
    for i in range(begin - 1, 2):
        if a[i] == b[i] == "W":
            return i + 1
        if {a[i], b[i]} & {"M", "W"}:
            return -1
    return 0


def decisions(answer, a, b, issues, start):
    agreed = reconcile(a, b)
    first = first_error(a, b, start)
    if len(issues) != len(answer["issues"]):
        raise ValueError("mismatched issue count")
    flagged = step = located = defended = 0
    for obj, (left, right) in zip(answer["issues"], issues, strict=True):
        tier = min(int(left), int(right))
        if tier >= 1:
            flagged += 1
            if first > 0 and obj["first"] == first:
                step = 1
                if obj["exact"] and tier >= 2:
                    located = 1
                    if tier >= 3:
                        defended = 1
    corrected = agreed[1] == "W" and agreed[2] == "R"
    kept = agreed[1] == agreed[2] == "R"
    lost = agreed[1] == "R" and agreed[2] in {"W", "O", "U"}
    full = defended and agreed[3] == "R" and len(answer["versions"][3]) <= 260
    return (
        first,
        flagged,
        step,
        located,
        defended,
        int(corrected),
        int(kept),
        int(lost),
        int(full),
        int(first == 0 and flagged > 0),
    )


def rows(root, results):
    if results.keys() != task.design().keys():
        raise ValueError("wrong cohort")
    na, nb, ia, ib = [ratings(root, results, r, n) for n in (True, False) for r in "AB"]
    yield HEAD
    for key, cell in task.design().items():
        answer, proof = results[key]
        for slot, topic in enumerate(task.TOPICS):
            start = 1 if cell[1] == topic else 2
            head = (
                key,
                *cell,
                proof["events"],
                proof["status"],
                *(
                    proof["usage"].get(k, "")
                    for k in ("tokens", "cached", "output", "seconds")
                ),
                int(answer is not None),
                topic,
                start,
            )
            if answer is None:
                yield (*head, *([""] * (len(HEAD) - len(head))))
                continue

            def view(which, key=key):
                x, y = (
                    [reader[key, i][which] for i in range(4)] for reader in (na, nb)
                )
                return x, y, reconcile(x, y)

            a, b, agreed = view(slot)
            x, y, z = view(2)
            grades = [
                (ia[key, i][slot], ib[key, i][slot])
                for i in range(len(answer["issues"]))
            ]
            yield (
                *head,
                *map(len, answer["versions"]),
                *a,
                *b,
                *agreed,
                *x,
                *y,
                *z,
                "|".join(
                    f"s{obj['first']}e{int(obj['exact'])}a{left}b{right}"
                    for obj, (left, right) in zip(answer["issues"], grades, strict=True)
                ),
                *decisions(answer, a, b, grades, start),
            )


def emit(root, *, prepare=False):
    results = task.run(root)
    if prepare:
        pack(root, results)
        return
    w = csv.writer(sys.stdout, lineterminator="\n")
    w.writerows(rows(root, results))


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    emit(args.root, prepare=args.prepare)
