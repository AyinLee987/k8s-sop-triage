"""Score v3 four-order trials without preselecting outcomes by their timing bands."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from scripts.trajectory_review import write
from triage import holmes_io

from . import refusal as lab
from . import refusal_followup as policy
from . import refusal_owner as owner

_ARMS = {key: key for key in lab.ARMS + lab.OWNER_ARMS}
_HTTP = {"http_ms", "status", "barrier_us", "total_us", "own_us"}


def _inventory(data):
    # An absent block still contributes five investigations. Never inspect its timings here.
    if (
        type(data) is not dict
        or data.keys() != {"version", "revision", "orders", "trials", "batch", "profile"}
        or type(data["batch"]) is not str
        or not re.fullmatch("[0-9a-f]{16}", data["batch"])
        or type(data["profile"]) is not str
        or data["profile"] not in lab.FIELD
        or type(data["version"]) is not int
        or data["version"] != 3
        or data["revision"] != lab.upstream.REVISION
        or type(data["orders"]) is not int
        or type(data["trials"]) is not list
        or not 1 <= len(data["trials"]) <= 25
        or data["orders"] != 4 * (3 + 17 * len(data["trials"]))
        or any(b is not None and (type(b) is not dict or not b.keys() <= _ARMS.keys()) for b in data["trials"])
    ):
        raise ValueError("invalid v3 trial inventory")


def _valid(rows, slot):
    if type(rows) is not list or len(rows) != 4:
        return False
    for i, row in enumerate(rows):
        if (
            type(row) is not dict
            or not _HTTP <= row.keys() <= _HTTP | {"slot_us"}
            or any(type(row[k]) is not int or row[k] < 0 for k in _HTTP)
            or row["status"] != (200 if i else 500)
            or row["own_us"] > row["total_us"]
            or (not i and row["own_us"] != 0)
            # HTTP measurements are truncated to whole milliseconds.
            or (row["barrier_us"] + row["total_us"]) // 1000 > row["http_ms"]
        ):
            return False
        # A broken wait measurement must not poison an HTTP-only comparison.
        if slot and (
            type(row.get("slot_us")) is not int
            or not 0 <= row["slot_us"] <= row["total_us"]
            or (not i and row["slot_us"] != 0)
        ):
            return False
    return True


def _case(block, origin, arm, expected, budget):
    # Resolve addresses without dereferencing unrequested pages. The G experiment
    # has no independent background release control, even if its observations drift.
    keys = {"baseline": arm, "slot": arm, **owner.controls(_ARMS, arm)}
    if arm.startswith("H"):
        keys.update(release_background="H0" + arm[2:], release_and_other="H010")
    issues = Counter()

    def read(name):
        key = keys.get(name)
        page = block.get(key)
        slot = name == "slot"
        if page is None:
            issues["missing"] += 1
            return None
        if type(page) is not dict or page.keys() != {"source", "rows"} or page["source"] != f"{origin}/{key}":
            issues["misplaced"] += 1
            return None
        rows = page["rows"]
        if not _valid(rows, slot):
            issues["invalid"] += 1
        elif slot:
            return [row["slot_us"] for row in rows[1:]]
        else:
            return policy.previous._http(rows)
        return None

    base = read("baseline")
    result = (
        policy.investigate(base, read, extra=budget)
        if base is not None
        else {"verdict": "inconclusive", "reads": [], "extra": 0}
    )
    verdict = result["verdict"]
    return {
        "cases": 1,
        "correct": int(verdict == expected),
        "unknown": int(verdict == "inconclusive"),
        "unsupported": int(verdict not in ("inconclusive", expected)),
        "reads": len(result["reads"]),
        "added": result["extra"],
        "missing": issues["missing"],
        "invalid": issues["invalid"],
        "misplaced": issues["misplaced"],
    }


def compare(data):
    """Compare against designed conditions, not a timing-derived causal ground truth.

    Missing, misplaced and invalid pages are subsets of unknown. Failed attempts count as
    reads; the initial baseline is free, including when it is unusable.
    """
    _inventory(data)
    totals = [Counter() for _ in range(4)]
    groups = {}
    for arm, expected in policy._EXPECTED.items():
        groups[arm] = []
        for budget, total in enumerate(totals):
            group = Counter()
            for idx, block in enumerate(data["trials"]):
                origin = f"{data['batch']}/{data['profile']}/{idx}"
                group.update(_case(block or {}, origin, arm, expected, budget))
            groups[arm].append(dict(group))
            total.update(group)
    return {
        "version": 1,
        "profile": data["profile"],
        "orders": data["orders"],
        "blocks": len(data["trials"]),
        "by_extra_budget": [dict(row) for row in totals],
        "by_arm": groups,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("trials", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    result = compare(holmes_io.read_response(args.trials))
    write(args.out, result)
    print(json.dumps(result["by_extra_budget"]))


if __name__ == "__main__":
    main()
