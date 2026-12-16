"""Freeze a first action before revealing its evidence. Score only the complete synthetic collection."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from hashlib import sha256
from itertools import combinations
from pathlib import Path

from experiments.log_sample import handoff as h
from triage.holmes_io import parse_json

LOCK = "70ca0e031ec38ae9fb4c5b5e5be010c5001a3bd000eb3d0532b0206875da2e11"


def _require(ok):
    if not ok:
        raise ValueError("unverified handoff material")


def _answers(rows, raw, *, final):
    _require(type(raw) is bytes and len(raw) <= 8192)
    replies = parse_json(raw)
    expected = {row["id"] for row in rows}
    _require(type(replies) is list and len(replies) == len(expected) == len(rows))
    result = {}
    for answer in replies:
        _require(type(answer) is list and len(answer) == (3 if final else 2))
        _require(all(type(v) is str for v in answer))
        key, *values = answer
        _require(key in expected and key not in result)
        if final:
            # A reference to a hidden or nonexistent line is a wrong answer, not grounds to retry.
            _require(all(re.fullmatch(r"(?:N|U|[PR][0-9]{1,6})", v) for v in values))
        else:
            _require(values[0] in h.ACTIONS)
        result[key] = values if final else values[0]
    return result


def _file(root, name):
    path = root / name
    _require(not path.is_symlink() and path.resolve().parent == root.resolve())
    return path


def _read(root, name):
    path = _file(root, name)
    _require(path.is_file() and path.stat().st_size <= 65536)
    return path.read_bytes()


def _save(root, name, data):
    with _file(root, name).open("xb") as stream:
        stream.write(data)


def _check(root, bank):
    _require(h.seal(bank) == LOCK and _read(root, "commitment.sha256") == (LOCK + "\n").encode())


def _panel(root, bank, key):
    _require(key in bank)
    rows = bank[key]
    _require(_read(root, key + ".txt") == h.packet(rows).encode())
    return rows


def _reveal(rows, choices):
    actions = _answers(rows, choices, final=False)
    packet = h.packet(rows, actions).encode()
    commitment = sha256(LOCK.encode() + b"\x00" + choices + b"\x00" + packet).hexdigest()
    return actions, packet, commitment


def _opened(root, key, rows):
    actions, packet, commitment = _reveal(rows, _read(root, key + ".choices.json"))
    _require(_read(root, key + ".round2.txt") == packet)
    _require(_read(root, key + ".sha256") == commitment.encode())
    return actions, commitment


def submit(root, bank, key, raw, *, final):
    _check(root, bank)
    rows = _panel(root, bank, key)
    if final:
        _, commitment = _opened(root, key, rows)
        _answers(rows, raw, final=True)
        _save(root, key + ".answers.json", raw)
        return sha256(commitment.encode() + raw).hexdigest()
    actions, packet, commitment = _reveal(rows, raw)
    _require(len(actions) == len(rows))
    _save(root, key + ".choices.json", raw)
    _save(root, key + ".sha256", commitment.encode())
    _save(root, key + ".round2.txt", packet)
    return commitment


def score(ticket, action, answers):
    reference = h.reference(ticket, action)
    targets = h.reachable(ticket)
    selected = action in targets
    correct = answers == reference
    cited = selected and answers["AB".index(action)] == reference["AB".index(action)]
    selected_source = ticket.sides["AB".index(action)] if action != "-" else None
    item = {
        "tickets": 1,
        "recoverable": int(bool(targets)),
        "selected": int(selected),
        "cited": int(cited),
        "both_correct": int(correct),
        "resolved": int(correct and "U" not in reference),
        "used": int(selected_source is not None),
        "no_new_rows": int(bool(selected_source and (not selected_source.more or selected_source.expired))),
        "unknown_required": reference.count("U"),
        "unknown_correct": 0,
        "unsupported_clean": 0,
        "wrong_citation": 0,
    }
    for truth, answer in zip(reference, answers, strict=True):
        item["unknown_correct"] += int(truth == answer == "U")
        item["unsupported_clean"] += int(truth == "U" and answer == "N")
        item["wrong_citation"] += int(answer.startswith(("P", "R")) and answer != truth)
    return item


def _compare(a, b, metric):
    _require(a.keys() == b.keys())
    counts = Counter({"gained": 0, "lost": 0, "both": 0, "neither": 0})
    for name, record in a.items():
        if metric in ("cited", "selected") and not record["recoverable"]:
            continue
        x, y = record[metric], b[name][metric]
        counts["gained" if y > x else "lost" if x > y else "both" if y else "neither"] += 1
    return dict(counts)


def evaluate(root, bank):
    _check(root, bank)
    ledger = {}
    cases = {arm: {} for arm in h.ARMS}
    groups = {arm: {} for arm in h.ARMS}
    totals = {arm: Counter() for arm in h.ARMS}
    for key in sorted(bank):
        rows = _panel(root, bank, key)
        actions, digest = _opened(root, key, rows)
        raw = _read(root, key + ".answers.json")
        answers = _answers(rows, raw, final=True)
        ledger[key] = sha256(digest.encode() + raw).hexdigest()
        for row in rows:
            ticket, arm, code = row["ticket"], row["arm"], row["id"]
            _require(ticket.name not in cases[arm])
            item = score(ticket, actions[code], answers[code])
            cases[arm][ticket.name] = item
            totals[arm].update(item)
            groups[arm].setdefault(ticket.group, Counter()).update(item)
    _require(all(row["tickets"] == 33 and row["recoverable"] == 24 for row in totals.values()))
    pairs = {
        f"{a}_to_{b}": {
            k: _compare(cases[a], cases[b], k) for k in ("selected", "cited", "both_correct", "resolved")
        }
        for a, b in combinations(h.ARMS, 2)
    }
    return {"design": LOCK, "receipt": h._key(ledger), "totals": totals, "groups": groups, "paired": pairs}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    step = parser.add_mutually_exclusive_group(required=True)
    step.add_argument("--choose", metavar="PANEL")
    step.add_argument("--answer", metavar="PANEL")
    step.add_argument("--score", action="store_true")
    args = parser.parse_args(argv)
    bank = h.panels()
    try:
        if args.score:
            print(json.dumps(evaluate(args.root, bank), indent=2))
        else:
            print(
                submit(
                    args.root,
                    bank,
                    args.choose or args.answer,
                    sys.stdin.buffer.read(8193),
                    final=args.answer is not None,
                )
            )
    except (ValueError, OSError, RecursionError):
        parser.error("missing, duplicate or inconsistent handoff data")


if __name__ == "__main__":
    main()
