"""Audit zero interface-counter statements on the fixed FL learning histories.

python -m scripts.interface_claims LAB BLIND_ROOT [--csv]
Private inputs stay local. The CSV retains positions, not the lifted passages.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

from scripts import log_source_claims as holmes
from scripts import secondary_review as codex
from scripts.harness_session import safe
from triage import trajectory

OUTPUT = Path(__file__).resolve().parents[1] / "docs" / "INTERFACE_CLAIMS.csv"
TERM = re.compile(r"0 ?丢包|丢包为? ?0|无丢包", re.IGNORECASE)
KEYS = {"id", "label", "quote", "action", "why", "support"}
LEVEL = set("EXDCONU")


def corpus(lab):
    samples = {}
    for run, history, _ in holmes.ordered():
        rows = holmes.prose(history)
        for turn, text in rows.items():
            samples[run, int(turn), turn == list(rows)[-1]] = text
    if len(samples) != 76 or sum(k[2] for k in samples) != 24:
        raise ValueError("learning transcripts changed")
    for (case, author), paper in codex.inputs(lab).items():
        samples[case + "-" + author, 0, True] = paper["report"]
    for body in samples.values():
        safe(body)
        if codex.BLIND.search(body) or re.search(r"\bFL[0-9]{2}\b", body):
            raise ValueError("masking")
    return samples


def assignment(samples, reader):
    order = sorted(samples)
    random.Random(2026122989 + "AB".index(reader)).shuffle(order)
    sizes = [0] * 5
    counts = Counter()
    ids = {}
    for key in order:
        j = min(range(5), key=lambda j: sizes[j])
        sizes[j] += len(samples[key])
        counts[j] += 1
        ids[f"{j + 1}{counts[j]:02}"] = key
    return ids


def structured(key, body):
    if not key[2]:
        return "intermediate"
    record = {"result": body}
    _, state = trajectory._final_report(record)
    if state != "complete":
        return state
    claims = trajectory.review(record)["claims"]
    return "hit" if any("zero_drops" in c.get("tags", ()) for c in claims) else "miss"


def anchor(body, quote, required):
    if not required:
        if quote != "":
            raise ValueError("unexpected citation")
        return -1, 0
    if (
        not quote.strip()
        or body.find(quote) < 0
        or body.find(quote) != body.rfind(quote)
    ):
        raise ValueError("citation missing or ambiguous")
    return body.index(quote), len(quote)


def locate(body, vote):
    if set(vote) != KEYS or not all(type(v) is str for v in vote.values()):
        raise ValueError("annotation fields")
    label = vote["label"]
    explicit = label in {"E", "X", "D"}
    if label not in LEVEL or vote["support"] not in (
        {"only", "mixed"} if explicit else {"none"}
    ):
        raise ValueError("annotation scope")
    return (
        label,
        vote["support"],
        *anchor(body, vote["quote"], label not in {"N", "U"}),
        *anchor(body, vote["action"], explicit),
    )


def read(samples, root, reader):
    mapping = assignment(samples, reader)
    records = {}
    for batch in range(1, 6):
        path = root / f"{reader}{batch}"
        for line in (path / "votes.jsonl").read_text(encoding="utf-8-sig").splitlines():
            vote = json.loads(line)
            ident = vote["id"]
            if (
                ident not in mapping
                or ident[0] != str(batch)
                or mapping[ident] in records
            ):
                raise ValueError("batch assignment")
            key = mapping[ident]
            text = samples[key]
            if (path / (ident + ".txt")).read_bytes() != text.encode():
                raise ValueError("altered article")
            records[key] = locate(text, vote)
    if records.keys() != samples.keys():
        raise ValueError("incomplete readings")
    return records


FIELDS = (
    "run",
    "turn",
    "terminal",
    "term",
    "structured",
    *(
        r + "_" + k
        for r in ("a", "b")
        for k in ("label", "support", "start", "size", "decision", "length")
    ),
)


def rows(samples, first, second):
    for key, text in sorted(samples.items()):
        run, turn, terminal = key
        yield (
            run,
            turn,
            int(terminal),
            int(bool(TERM.search(text))),
            structured(key, text),
            *first[key],
            *second[key],
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("--csv", action="store_true")
    args = parser.parse_args()
    samples = corpus(args.lab)
    data = [FIELDS, *rows(samples, *(read(samples, args.root, r) for r in "AB"))]
    if args.csv:
        csv.writer(sys.stdout, lineterminator="\n").writerows(data)
    else:
        with OUTPUT.open("r", encoding="utf8", newline="") as f:
            if list(csv.reader(f)) != [list(map(str, row)) for row in data]:
                raise ValueError("changed ledger")
        print("OK", len(data) - 1)


if __name__ == "__main__":
    main()
