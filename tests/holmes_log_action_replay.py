"""Regrade the archived actions without a model. Optionally regenerate all delivered text."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import holmes_log_actions as lab
from holmes_log_action_scores import parse, score, support

from triage.redecision import require

DATA = Path(__file__).parent / "fixtures" / "holmes_log_actions.json"
ARCHIVE = "a49f5b0a66c743240de1b2b64e687ebcc96c6e0b6dac44ec0af937e619873a7e"


def verify_delivery(rows, cases):
    require(len(cases) == len(lab.JOBS))
    for row, (code, (i, observed)) in zip(rows, lab.assignment().items(), strict=True):
        require(row["code"] == code)
        start, review, receipts = lab.text(cases[i], observed)
        _, request = parse(row["review"])
        require(row["sha256"] == lab.digest(start, review, receipts[request]))


def compare(rows):
    result = score(rows)
    result["unique_delivery"] = {}
    for arm, group in ((False, "ordinary"), (True, "status")):
        seen = Counter(r["sha256"] for r in rows if lab.assignment()[r["code"]][1] == arm)
        result["unique_delivery"][group] = len(seen)
    affected = set()
    for row, (i, arm) in zip(rows, lab.assignment().values(), strict=True):
        if arm and parse(row["first"])[1] != parse(row["review"])[1]:
            affected.add(row["sha256"])
    result["unique_delivery"]["changed_in_status"] = len(affected)
    result["reference"] = {}
    # These are ceilings on evidence at a fixed read budget, not additional model runs.
    for arm, group in ((False, "ordinary"), (True, "status")):
        result["reference"][group] = {
            action: {
                "reads": len(lab.ACTIONS[action]) * len(lab.JOBS),
                "answerable": sum(support(i, arm, action) != "U" for i in range(len(lab.JOBS))),
            }
            for action in ("-", "B")
        }
        result[group].update(wrong_after_unchanged_target=0, overlooked_new_proof=0)
    for row, (i, arm) in zip(rows, lab.assignment().values(), strict=True):
        initial = support(i, False, "-")
        known = support(i, arm, "-")
        group = result["status" if arm else "ordinary"]
        if parse(row["first"])[0] == initial and parse(row["review"])[0] != known:
            if initial == known:
                group["wrong_after_unchanged_target"] += 1
            elif parse(row["review"])[0] == "U":
                group["overlooked_new_proof"] += 1
    return result


def replay(source=None, binary=None, path=DATA):
    data = json.loads(path.read_text(encoding="utf-8"))
    require(lab.digest(data) == ARCHIVE)
    require(source is not None or binary is None)
    if source is not None:
        verify_delivery(data["rows"], lab.deck(source, binary))
    return compare(data["rows"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, help="pinned Holmes checkout to verify delivered text")
    cli.add_argument("--kubectl", help="local binary for the loopback fixture, requires --source")
    args = cli.parse_args()
    print(json.dumps(replay(args.source, args.kubectl), indent=2))
