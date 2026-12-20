"""Prepare private FL decisions and reveal at most one original tool reply per reader.

The output contains real tool messages. Keep it local. Give a reader only its
assigned packet, then its receipt. Do not publish the directory or original run IDs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import holmes_io, redecision
from triage.redecision import digest, require

_MANIFEST = "4ebab05c9129670974d5d1110ae572407a82b6673f5ee91bb0afbefc96338aab"
_ARMS = ("plain", "coached")


def _records():
    """Hash ordered training inputs. Do not scan or open evaluation banks."""
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    require(tuple(path.name for path in paths) == trajectory_cost.FILES)
    checks = [hashlib.sha256(holmes_io.read_payload(path)).digest() for path in paths]
    require(hashlib.sha256(b"".join(checks)).hexdigest() == _MANIFEST)
    for path, expected in zip(paths, checks, strict=True):
        body = holmes_io.read_payload(path)
        require(hashlib.sha256(body).digest() == expected)
        raw = holmes_io.parse_object(body)
        require(type(raw["num_compactions"]) is int and raw["num_compactions"] == 0)
        yield path.stem, raw


def histories():
    for case, raw in _records():
        yield case, holmes_io.evidence_history(raw), raw["tool_calls"]


def cohort():
    cases = {}
    for case, history, archive in histories():
        selected = redecision.freeze(history)
        if selected:
            cut, base, advice = selected
            cases[case] = (base, advice, cut, history, archive)
    require(len(cases) == 4)
    return cases


def _write(path, value):
    with path.open("x", encoding="utf8") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")


def _read(path):
    require(not path.is_symlink() and not getattr(path, "is_junction", lambda: False)())
    require(path.is_file() and path.stat().st_size <= 4 * 1024 * 1024)
    return holmes_io.parse_object(path.read_bytes())


def _packet(base, notes, arm):
    return {**base, "review": notes if arm == "coached" else []}


def prepare(folder):
    cases = cohort()
    folder.mkdir(mode=0o700, exist_ok=False)
    jobs = [(case, arm) for case in cases for arm in _ARMS]
    secrets.SystemRandom().shuffle(jobs)
    plan = {}
    for case, arm in jobs:
        base, notes = cases[case][:2]
        ticket = secrets.token_hex(8)
        sub = folder / ticket
        sub.mkdir(mode=0o700)
        packet = _packet(base, notes, arm)
        _write(sub / "packet.json", packet)
        plan[ticket] = {
            "case": case,
            "arm": arm,
            "prefix": digest(base),
            "packet": digest(packet),
        }
    _write(folder / "private.json", plan)
    return {"tickets": list(plan), "binding": digest(plan)}


def load(folder, binding):
    require(
        not folder.is_symlink() and not getattr(folder, "is_junction", lambda: False)()
    )
    plan = _read(folder / "private.json")
    require(digest(plan) == binding)
    cases = cohort()
    require(len(plan) == 2 * len(cases))
    require(
        {(r["case"], r["arm"]) for r in plan.values()}
        == {(k, a) for k in cases for a in _ARMS}
    )
    for ticket, row in plan.items():
        require(re.fullmatch("[0-9a-f]{16}", ticket))
        base, notes = cases[row["case"]][:2]
        path = folder / ticket
        require(
            not path.is_symlink() and not getattr(path, "is_junction", lambda: False)()
        )
        packet = _packet(base, notes, row["arm"])
        require(row["prefix"] == digest(base) and row["packet"] == digest(packet))
        require(holmes_io._same_json(packet, _read(path / "packet.json")))
    return cases, plan


def _receipt(case, decision):
    _, _, cut, history, calls = case
    response = redecision.reveal(history, calls, cut, decision)
    return {"decision_digest": digest(decision), **response}


def reveal(folder, binding, ticket):
    cases, plan = load(folder, binding)
    require(ticket in plan)
    sub = folder / ticket
    require(not (sub / "answer.json").exists())
    receipt = _receipt(cases[plan[ticket]["case"]], _read(sub / "decision.json"))
    _write(sub / "receipt.json", receipt)
    return {"status": receipt["status"], "binding": digest(receipt)}


def collect(folder, binding, receipts):
    """Revalidate every decision and answer before linking anonymized pairs for marking."""
    cases, plan = load(folder, binding)
    require(type(receipts) is dict and receipts.keys() == plan.keys())
    pairs = {}
    for ticket, row in plan.items():
        sub = folder / ticket
        case = row["case"]
        expected = _receipt(cases[case], _read(sub / "decision.json"))
        require(holmes_io._same_json(expected, _read(sub / "receipt.json")))
        require(digest(expected) == receipts[ticket])
        sid, repeat = case.split("-r")
        pair = pairs.setdefault(
            case, {"sid": sid, "repeat": int(repeat), "prefix": row["prefix"]}
        )
        pair[row["arm"]] = _read(sub / "answer.json")
    return list(pairs.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--binding")
    parser.add_argument("--ticket")
    args = parser.parse_args()
    try:
        if args.binding is None and args.ticket is None:
            result = prepare(args.folder)
        else:
            require(args.binding and args.ticket)
            result = reveal(args.folder, args.binding, args.ticket)
    except (
        KeyError,
        ValueError,
        TypeError,
        OSError,
        RecursionError,
        IndexError,
        OverflowError,
    ):
        parser.exit(2, "Could not verify the private decision replay.\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
