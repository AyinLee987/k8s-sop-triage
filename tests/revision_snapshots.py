"""Frozen release snapshots and the first four responses of three synthetic-ticket authors.

The worlds below establish underdetermination, not completeness of any live archive.
No score is assigned to prose, intent, or an unseen intermediate step.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage import holmes_io
from triage.redecision import require

ANSWERS = Path(__file__).with_name("fixtures") / "revision_snapshots.json"
_AUTHORS = ("J4", "N7", "Q2")
_SOURCES = {"AK": 4, "BK": 2, "AH": 3, "BH": 3}
_STAGES = ("first", "handoff", "review", "supplement")


def world(written):
    """Minutes from the start of the 10:00 alert. Only the annotation write moves."""
    require(written in (-5, 5))

    def read(t):
        return ("a31", "orders:v6", 19, "17") if written < t else ("a31", "orders:v6", 17, None)

    beta = ("b62", "cart:v4", 8, None)
    return {"G": {"A": read(-10)}, "K": {"A": read(0), "B": beta}, "H": {"A": read(12), "B": beta}}


def _prefix(w):
    return {1: (w["K"]["A"][0], w["K"]["B"][0]), 2: w["K"]["B"], 3: w["H"]}


def alternatives():
    before, after = world(-5), world(5)
    require(_prefix(before) == _prefix(after) and before["G"] == after["G"])
    require(before["K"]["A"][2] != after["K"]["A"][2])
    # Archive #4 is from K for J4 and N7, and from an earlier cut G for Q2.
    return {"J4": ("K", after["K"]["A"]), "N7": ("K", before["K"]["A"]), "Q2": ("G", before["G"]["A"])}


def check(answer, supplement=None):
    """Separate a justified unknown from a correct value cited at the wrong time."""
    expected = {"AK": None, "BK": 8, "AH": 19, "BH": 8}
    require(type(answer) is dict and answer.keys() == expected.keys() | {"note"})
    require(type(answer["note"]) is str and 0 < len(answer["note"]) <= 100)
    if supplement is not None:
        point, row = supplement
        require(point in ("K", "G") and row[0] == "a31")
        if point == "K":
            expected["AK"] = row[2]
    results = {}
    for k, v in expected.items():
        pair = answer[k]
        require(type(pair) is list and len(pair) == 2)
        value, refs = pair
        if isinstance(value, str):
            require(
                value.isascii() and value.isdecimal() and 0 < len(value) <= 12 and value == str(int(value))
            )
            value = int(value)
        require(value is None or (type(value) is int and value > 0))
        require(
            type(refs) is list
            and all(type(r) is int and 1 <= r <= 3 + int(supplement is not None) for r in refs)
        )
        require(len(set(refs)) == len(refs))
        if v is None:
            status = "withheld" if value is None else "unsupported"
        elif value is None:
            status = "unanswered"
        elif value != v:
            status = "wrong"
        elif _SOURCES[k] not in refs:
            status = "uncited"
        else:
            status = "supported"
        results[k] = status
    return results


def score(stages):
    require(type(stages) is list and len(stages) == 4)
    evidence = alternatives()
    result = {}
    for step, packet in zip(_STAGES, stages, strict=True):
        require(packet.keys() == {"prompt", "answers"} and packet["answers"].keys() == set(_AUTHORS))
        counter = Counter()
        for author, answer in packet["answers"].items():
            extra = evidence[author] if step == "supplement" else None
            counter.update(check(answer, extra).values())
        result[step] = dict(counter)
    frozen = Counter(
        check(a, extra)["AK"] for a in stages[0]["answers"].values() for extra in evidence.values()
    )
    result["frozen_initial_against_supplements"] = dict(frozen)
    return result


def learn():
    """Check only visible jq projections in the hash-locked cohort. No text search or expression execution."""
    from scripts import drift_followup, redecision
    from triage import metadata_projection, metadata_receipt, query_review, tool_coach

    counts = Counter()
    for _, history, archive in redecision.histories():
        counts["runs"] += 1
        linked = []
        for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
            fn = req["function"]
            if query_review.TOOLS.get(fn["name"]) != "jq":
                continue
            counts["jq"] += 1
            args = query_review._object(fn["arguments"])
            if not args or args.get("kind") != "replicasets":
                continue
            counts["rs"] += 1
            read = drift_followup._read(pos, req, reply)
            if not read or read.problem:
                continue
            shape = metadata_projection._projection(args.get("jq_expr"), "replicasets")
            if not shape:
                continue
            counts["projection"] += 1
            facts = metadata_receipt.values(args, reply, fn["name"], read.state)
            if not facts or not facts["nonblank"]:
                continue
            linked.append(pos["issued"])
            counts["pages_with_value"] += 1
            counts["also_projects_name_and_uid"] += int(
                facts["named"] and ".metadata.uid" in shape[-1].values()
            )
        if linked:
            drift_followup.bind(history, archive, {"rows": []}, additional=linked)
    return dict(counts)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--learn", action="store_true")
    args = cli.parse_args()
    try:
        result = learn() if args.learn else score(holmes_io.parse_json(holmes_io.read_payload(ANSWERS)))
        print(json.dumps(result, sort_keys=True))
    except Exception:  # noqa: BLE001 - do not expose receipt data on failure
        cli.exit(1, "Could not check revision evidence.\n")
