"""Two independent readings of visible health claims, anchored to the original replies."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path

from scripts import log_source_claims as source
from scripts.harness_session import digest, get

PAPER = Path(__file__).resolve().parents[1] / "docs" / "HEALTH_EXCLUSIONS.csv"
PRIVATE = {
    "id",
    "readable",
    "signals",
    "level",
    "turn",
    "quote",
    "target",
    "support",
    "retained",
    "withdrawn",
    "stop",
    "why",
}
FLAGS = ("retained", "withdrawn", "stop")
FIELDS = (
    "id",
    "reader",
    "readable",
    "signals",
    "level",
    "turn",
    "start",
    "size",
    "anchor",
    "support",
    *FLAGS,
    "prose_hash",
)
TYPES = "PTERH"


def read_batch(root, reader, batch):
    rows = get(root / f"judgement-{reader}{batch}.json")
    if not isinstance(rows, list) or sorted(r["id"] for r in rows) != list(
        range(batch * 8 - 7, batch * 8 + 1)
    ):
        raise ValueError("incomplete read batch")
    return sorted(rows, key=lambda r: r["id"])


def original():
    with PAPER.with_name("LOG_SOURCE_CLAIMS.csv").open(
        encoding="utf-8", newline=""
    ) as f:
        rows = list(csv.DictReader(f))
    if len(rows) != 24 or [int(r["paper"]) for r in rows] != list(range(1, 25)):
        raise ValueError("cohort changed")
    return rows


def bind(paper, reader, r):
    if not PRIVATE <= r.keys() or not all(
        type(r[k]) is bool for k in ("readable", *FLAGS)
    ):
        raise ValueError("missing or invalid annotations")
    if type(r["turn"]) is not int or type(r["level"]) is not int:
        raise ValueError("invalid turn or strength")
    quote = r["quote"]
    raw = paper.get(str(r["turn"]), "")
    start = raw.find(quote) if quote else -1
    if r["level"] and (not quote or start < 0):
        raise ValueError(f"unmatched passage {reader} {r['id']}")
    if not r["level"] and quote:
        raise ValueError("unexpected quote")
    return dict(
        id=str(r["id"]),
        reader=reader,
        readable=str(int(r["readable"])),
        signals=r["signals"],
        level=str(r["level"]),
        turn=str(r["turn"]),
        start=str(start),
        size=str(len(quote)),
        anchor=digest(quote) if quote else "",
        support=r["support"],
        **{k: str(int(r[k])) for k in FLAGS},
        prose_hash=digest(paper),
    )


def replay(root):
    source.pack(root, True)
    for reader in "ab":
        for batch in range(1, 4):
            for r in read_batch(root, reader, batch):
                yield bind(get(root / f"paper-{r['id']:02}.json"), reader, r)


def valid(r, ref):
    if set(r) != set(FIELDS) or r["prose_hash"] != ref["prose_hash"]:
        raise ValueError("source mismatch")
    if any(r[k] not in ("0", "1") for k in ("readable", *FLAGS)):
        raise ValueError("unbound decision")
    if r["level"] not in ("0", "1", "2", "3"):
        raise ValueError("invalid strength")
    level = int(r["level"])
    sig = r["signals"]
    if set(sig) - set(TYPES) or len(sig) != len(set(sig)) or bool(sig) != bool(level):
        raise ValueError("invalid health evidence")
    if level:
        if not (
            0 < int(r["turn"]) <= int(ref["turns"])
            and int(r["start"]) >= 0
            and int(r["size"]) > 0
            and re.fullmatch("[0-9a-f]{64}", r["anchor"])
        ):
            raise ValueError("invalid passage anchor")
    elif (r["turn"], r["start"], r["size"], r["anchor"]) != ("0", "-1", "0", ""):
        raise ValueError("spurious passage anchor")
    if level >= 2:
        if r["support"] not in ("alone", "mixed", "direct"):
            raise ValueError("missing basis")
    elif r["support"] or any(r[k] != "0" for k in FLAGS):
        raise ValueError("unjustified claim")
    return level


def summary(rows):
    stats = Counter()
    index = {}
    for r in rows:
        key = (int(r["id"]), r["reader"])
        if key in index:
            raise ValueError("duplicate annotation")
        index[key] = r
    if set(index) != {(i, v) for i in range(1, 25) for v in "ab"}:
        raise ValueError("incomplete judgments")
    for n, ref in enumerate(original(), 1):
        a, b = pair = [index[n, v] for v in "ab"]
        x, y = [valid(r, ref) for r in pair]
        if not (a["readable"] == b["readable"] == ref["final"] == "1"):
            stats["unreadable"] += 1
            continue
        stats["readable"] += 1
        for i in range(1, 4):
            for label, v in (
                ("a", x),
                ("b", y),
                ("either", max(x, y)),
                ("both", min(x, y)),
            ):
                stats[f"{label}_ge{i}"] += int(v >= i)
        stats["same_level"] += int(x == y)
        stats["same_signals"] += int(set(a["signals"]) == set(b["signals"]))
        if min(x, y) >= 2:
            # Overlap is only an anchor for manual adjudication, not semantic agreement.
            start = max(int(r["start"]) for r in pair)
            end = min(int(r["start"]) + int(r["size"]) for r in pair)
            stats["same_passage"] += int(a["turn"] == b["turn"] and end > start)
            stats["both_in_final"] += int(a["turn"] == b["turn"] == ref["turns"])
            stats["same_support"] += int(a["support"] == b["support"])
            stats["alone_both"] += int(a["support"] == b["support"] == "alone")
        if max(x, y) >= 2:
            stats["either_prior"] += int(
                any(
                    int(r["level"]) >= 2 and int(r["turn"]) < int(ref["turns"])
                    for r in pair
                )
            )
        for kind in TYPES:
            stats[kind + "_either"] += int(any(kind in r["signals"] for r in pair))
            stats[kind + "_both"] += int(all(kind in r["signals"] for r in pair))
        for flag in FLAGS:
            stats[flag + "_either"] += int(any(r[flag] == "1" for r in pair))
    return dict(stats)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path)
    cli.add_argument("--csv", action="store_true")
    args = cli.parse_args()
    if args.root:
        rows = list(replay(args.root))
    else:
        with PAPER.open(encoding="utf8", newline="") as f:
            rows = list(csv.DictReader(f))
    report = summary(rows)
    if args.csv:
        writer = csv.DictWriter(sys.stdout, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        return
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
