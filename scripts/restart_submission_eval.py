"""Rebuild the compact paired report or summarize it without archived reports."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

DEFAULT = Path(__file__).resolve().parents[1] / "docs" / "RESTART_SUBMISSION.csv"
ARMS = ("ordinary", "notice")
OUTCOMES = {
    "invalid",
    "malformed",
    "keep",
    "quote",
    "other",
    "source",
    "implicit",
    "cross_page",
    "correct",
}
GATES = ("all", "original", "first", "extra", "union")
# Hand-review keyed on exact edit, irrespective of arm. "implicit" identifies
# edits which still lack an explicit statement about the limit of coverage.
JUDGMENTS = {
    "3718474": "correct",
    "6975933": "correct",
    "f585dbe": "implicit",
    "4617b57": "implicit",
    "66e7d39": "implicit",
    "dc92915": "implicit",
    "19539de": "implicit",
    "12a0c45": "implicit",
    "f26db6a": "implicit",
    "55be966": "correct",
    "8fb0ed4": "correct",
    "ab1143d": "cross_page",
    "f413396": "correct",
    "8deea60": "correct",
    "0d50a2d": "correct",
    "e15e839": "correct",
    "cf2123e": "correct",
    "8eb71f1": "correct",
    "214da03": "correct",
    "f1c0e45": "correct",
    "10010e6": "correct",
    "eee1b15": "correct",
    "1abbe7c": "correct",
}


def edit_id(ans):
    fields = [ans.get(k) for k in ("quote", "issued", "replacement")]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()[:7]


def build(root):
    from scripts import restart_submission_trial as trial

    items = trial.inputs()
    answers = {arm: trial.execute(root, arm, True) for arm in ARMS}
    seen = {}
    results = []
    for item in items:
        i = item["i"]
        g = item["gate"]
        label = (
            "clear" if i in trial.CLEAR else "mixed" if i in trial.MIXED else "absent"
        )
        row = {
            "run": item["case"],
            "claim": label,
            "original": g["old"],
            "first": g["blanket_early"],
            "extra": g["early"],
        }
        for arm in ARMS:
            for r in sorted(
                (r for r in answers[arm] if r["i"] == i), key=lambda r: r["run"]
            ):
                stage = r["check"]
                ans = r["given"] or {}
                key = edit_id(ans)
                sig = [ans.get(k) for k in ("quote", "issued", "replacement")]
                if seen.setdefault(key, sig) != sig:
                    raise ValueError("edit id collision")
                if stage == "inspect":
                    stage = JUDGMENTS[key]
                slot = arm + str(r["run"] + 1)
                row[slot] = stage
                row[slot + "_id"] = key if stage not in ("keep", "invalid") else ""
        results.append(row)
    return results


def eligible(row, gate):
    if gate not in GATES:
        raise ValueError("bad policy")
    if gate == "all":
        return True
    if gate == "union":
        return eligible(row, "original") or eligible(row, "extra")
    return int(row[gate]) == 1


def tally(rows, arm, gate):
    selected = [r for r in rows if eligible(r, gate)]
    count = Counter(selected=len(selected))
    for r in selected:
        kind = r["claim"]
        count["seen_" + kind] += 1
        decisions = [r[arm + str(k)] for k in (1, 2)]
        stable = all(d == "correct" for d in decisions)
        count["stable_" + kind] += int(stable)
        count["edits_" + kind] += sum(
            d not in ("keep", "invalid", "malformed") for d in decisions
        )
        count["risk_" + kind] += int(
            any(d not in ("keep", "invalid", "malformed") for d in decisions)
        )
        count["pairs_" + kind] += decisions.count("correct")
        count.update(decisions)
    return count


def validate(rows):
    ids = {r["run"] for r in rows}
    if (
        len(rows) != 20
        or len(ids) != 20
        or Counter(r["claim"] for r in rows) != {"clear": 6, "mixed": 4, "absent": 10}
    ):
        raise ValueError("incomplete submissions")
    for r in rows:
        if any(str(r[k]) not in ("0", "1") for k in ("original", "first", "extra")):
            raise ValueError("bad eligibility")
        for arm in ARMS:
            for n in (1, 2):
                k = arm + str(n)
                if r[k] not in OUTCOMES or bool(r[k + "_id"]) != (
                    r[k] not in ("keep", "invalid")
                ):
                    raise ValueError("bad decision")
                if r["claim"] == "absent" and r[k] == "correct":
                    raise ValueError("no claim to repair")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--csv", action="store_true")
    opts = parser.parse_args()
    if opts.root:
        rows = build(opts.root)
    else:
        with DEFAULT.open(encoding="utf8", newline="") as fp:
            rows = list(csv.DictReader(fp))
    validate(rows)
    if opts.csv:
        writer = csv.DictWriter(
            sys.stdout, fieldnames=list(rows[0]), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    else:
        for arm in ARMS:
            for gate in GATES:
                print(arm, gate, tally(rows, arm, gate))


if __name__ == "__main__":
    main()
