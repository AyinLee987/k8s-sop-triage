"""Separate versions of an investigation across local readers, then rebind their independent grades."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from random import SystemRandom

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import review_pairs
from scripts.trajectory_draft import _checked
from scripts.trajectory_review import write
from triage.holmes_io import read_response
from triage.reviewer import digest


def _require(ok):
    if not ok:
        raise ValueError("invalid review split")


def _read(path):
    return read_response(_checked(path))


def _sheet(sheet):
    key = _read(sheet / "private.json")
    batch = digest(key)
    reports = _read(sheet / "reports.json")
    _require(set(reports) == {"batch", "answers"} and reports["batch"] == batch)
    answers = reports["answers"]
    # Even a completely ungraded split must bind the exact source-backed display.
    _require(answers and digest(answers) == key["answers_digest"])
    _require(set(answers) == review_pairs._codes(key["runs"]))
    groups = []
    seen = set()
    for row in key["runs"].values():
        original = row["original"]
        if not original:
            _require(original is None and all(arm["code"] is None for arm in row["arms"].values()))
            continue
        group = {original: "original"}
        for name, arm in row["arms"].items():
            code = arm["code"]
            if code is not None:
                group.setdefault(code, name)
        _require(not seen.intersection(group))
        seen.update(group)
        for code in group:
            item = answers[code]
            _require(re.fullmatch("[a-f0-9]{32}", code))
            _require(
                set(item) == {"question", "report"} and item["question"] == key["questions"][row["question"]]
            )
            _require(re.fullmatch("[a-f0-9]{32}", item["question"]))
        groups.append(group)
    _require(seen == set(answers))
    return batch, answers, groups


def _allocate(groups):
    """Equalize the number of reports, using arm counts to break ties between eligible readers."""
    rng = SystemRandom()
    n = max(map(len, groups))
    slots = [[] for _ in range(n)]
    counts = [Counter() for _ in slots]
    order = list(groups)
    rng.shuffle(order)
    for group in sorted(order, key=len, reverse=True):
        free = list(range(n))
        rng.shuffle(free)
        # Assign alternatives before the original. Many runs have only an original.
        codes = list(group)
        rng.shuffle(codes)
        for code in sorted(codes, key=lambda c: group[c] == "original"):
            arm = group[code]
            reader = min(free, key=lambda r: (len(slots[r]), counts[r][arm]))
            slots[reader].append(code)
            counts[reader][arm] += 1
            free.remove(reader)
    for codes in slots:
        rng.shuffle(codes)
    return slots


def _check(groups, slots):
    _require(len(slots) == max(map(len, groups)))
    _require(all(type(row) is list and row and all(type(c) is str for c in row) for row in slots))
    _require(max(map(len, slots)) - min(map(len, slots)) <= 1)
    owner = {}
    for i, codes in enumerate(slots):
        for code in codes:
            _require(code not in owner)
            owner[code] = i
    _require(set(owner) == {code for group in groups for code in group})
    _require(all(len({owner[code] for code in group}) == len(group) for group in groups))


def _book(batch, answers, i, codes):
    shown = {k: answers[k] for k in codes}
    token = digest({"source": batch, "reader": i, "answers": shown})
    return {"batch": token, "answers": shown}


def split(sheet, out):
    batch, answers, groups = _sheet(sheet)
    slots = _allocate(groups)
    _check(groups, slots)
    _checked(out).mkdir(parents=True, exist_ok=False)
    write(out / "private.json", {"batch": batch, "slots": slots})
    for i, codes in enumerate(slots, 1):
        folder = out / f"r{i}"
        folder.mkdir()
        book = _book(batch, answers, i, codes)
        write(folder / "reports.json", book)
        write(folder / "grades.json", {"batch": book["batch"], "grades": dict.fromkeys(codes)})
    return {
        "readable": len(groups),
        "answers": len(answers),
        "multiple_versions": sum(len(row) > 1 for row in groups),
        "per_reader": sorted(map(len, slots)),
    }


def merge(sheet, root, out):
    batch, answers, groups = _sheet(sheet)
    plan = _read(root / "private.json")
    _require(set(plan) == {"batch", "slots"} and plan["batch"] == batch)
    slots = plan["slots"]
    _require(type(slots) is list)
    _check(groups, slots)
    grades = {}
    for i, codes in enumerate(slots, 1):
        folder = root / f"r{i}"
        book = _book(batch, answers, i, codes)
        _require(digest(_read(folder / "reports.json")) == digest(book))
        result = _read(folder / "grades.json")
        _require(set(result) == {"batch", "grades"} and result["batch"] == book["batch"])
        marks = result["grades"]
        _require(type(marks) is dict and set(marks) == set(codes))
        _require(all(v is None or type(v) is bool for v in marks.values()))
        grades.update(marks)
    write(_checked(out), {"batch": batch, "grades": grades})
    return {"answers": len(grades), "graded": sum(m is not None for m in grades.values())}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    subs = parser.add_subparsers(required=True)
    for name, run in (("split", split), ("merge", merge)):
        sub = subs.add_parser(name, allow_abbrev=False)
        sub.add_argument("sheet", type=Path)
        if run == merge:
            sub.add_argument("root", type=Path)
        sub.add_argument("--out", required=True, type=Path)
        sub.set_defaults(run=run)
    options = vars(parser.parse_args(argv))
    try:
        result = options.pop("run")(**options)
    except (ValueError, OSError, RecursionError, KeyError, TypeError, AttributeError):
        parser.exit(2, "Could not verify private review split.\n")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    main()
