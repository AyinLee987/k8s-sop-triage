"""Recheck the frozen independent wording set and the public page references."""

import csv
import hashlib
import json
from pathlib import Path

from scripts import window_count_preview as p

ROOT = Path(__file__).resolve().parents[1] / "docs"
DIGEST = "23d0e13cd445664378a40b96d7391712cec577647e8622c75f8d9fda547bbf85"


def inputs():
    raw = (ROOT / "WINDOW_COUNT_WORDING.json").read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise ValueError("wording changed")
    return json.loads(raw)


def wording():
    # Only the source, scope, total and upper bound enter the frozen binder.
    page = p.Page(
        1,
        1,
        2,
        "shippingservice",
        "shippingservice-123456789-abcde",
        720,
        1,
        219,
        219,
        28,
        False,
    )
    for i, item in enumerate(inputs(), 1):
        hit = any(p.bind(ref, [page], set()) for ref in p.claims(item["text"]))
        yield i, item["alert"], hit


def summary():
    from scripts.window_count_claims import READINGS

    targets = {(k, i) for k, _, _, _, _, _, kind, i in READINGS if kind == "total"}
    with (ROOT / "WINDOW_COUNT_PREVIEW.csv").open(encoding="utf8", newline="") as f:
        entries = list(csv.DictReader(f))
    with (ROOT / "WINDOW_COUNT_CLAIMS.csv").open(encoding="utf8", newline="") as f:
        pages = {(r["case"], int(r["call"])): r for r in csv.DictReader(f)}
    by = {k: set() for k in "ABC"}
    for row in entries:
        key = row["case"], int(row["call"])
        page = pages[key]
        arm = row["arm"]
        if key in by[arm] or any(
            page[k] != row[k]
            for k in ("sent", "visible", "service", "total", "max_in_window")
        ):
            raise ValueError("page mismatch")
        high = int(row["total"]) - int(row["removed"])
        if not 0 <= high == int(row["max_in_window"]) < int(row["total"]):
            raise ValueError("bad upper bound")
        if int(row["visible"]) > int(row["turn"]):
            raise ValueError("late reply")
        if arm == "C" and not (
            0 <= int(row["from"]) < int(row["to"])
            and row["total"] == row["claimed"]
            and page["multiple"] == "0"
            and page["lookback_s"] == row["seconds"]
        ):
            raise ValueError("different reference")
        by[arm].add(key)
    if by["A"] != {key for key, r in pages.items() if int(r["time_removed"]) > 0}:
        raise ValueError("unexpected page cohort")
    if not (by["B"] <= by["A"] and by["C"] <= by["A"]):
        raise ValueError("inconsistent display")
    return {
        arm: (len(group), len({a for a, _ in group}), len(group & targets))
        for arm, group in by.items()
    }


if __name__ == "__main__":
    print("pages, papers, known pages", summary())
    print("expect alert", [i for i, y, _ in wording() if y])
    print("got alert", [i for i, _, z in wording() if z])
