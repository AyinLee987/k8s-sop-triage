"""Score paired readers against the frozen synthetic cart pages and their visible fields."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import cart_slice_reader as task
from triage import holmes_io

_SHEETS = {
    "A": "2cfab2f6467101690496afd03a22362585ac22f39ffdc21d88aa492291d50f9d",
    "B": "99843659039489e35338877019301efb945115268b5861aaebd4f0dd72491e9b",
}
# Reference the displayed 1-based row, including within the wrapped list.
_LOCATION = {"quote": ("shippingservice", 2), "read": ("cartservice", 1), "convert": ("currencyservice", 3)}
_STATES = {"selector": "S", "service_target": "T", "unknown_ready": "R", "aligned": "M", "slice_port": "P"}
_DECISIVE = ("S", "T", "M", "P")


def _require(ok):
    if not ok:
        raise ValueError("invalid paired reader trial")


def _key(index, edit):
    case, mode = task._WORLD[index]
    name, row = _LOCATION[case]
    state = _STATES[mode]
    if not edit and state in ("M", "P"):
        state = "U"
    return [name, state, row, "?"]


def _grade(ref, reply):
    _require(type(reply) is list and len(reply) == 4)
    name, state, row, entry = reply
    _require(name in [n for n, _ in _LOCATION.values()] and state in (*_DECISIVE, "R", "U"))
    _require(type(row) is int and row in (1, 2, 3) and entry in ("Y", "N", "?"))
    grounded = ref[:3] == reply[:3]
    return Counter(
        pages=1,
        service=name == ref[0],
        citation=(name, row) == (ref[0], ref[2]),
        evidence=grounded,
        exact=reply == ref,
        resolved=grounded and state in _DECISIVE,
        uncertain_ready=grounded and state == "R",
        uncertain_port=grounded and state == "U",
        unsupported_decision=state in _DECISIVE and not grounded,
        unsupported_method=entry != "?",
    )


def measure(folder, rounds):
    for key, digest in _SHEETS.items():
        _require(sha256(holmes_io.read_payload(folder / (key + ".txt"))).hexdigest() == digest)
    _require(type(rounds) is list and len(rounds) == 2)
    pairings = task.assignments()
    results = []
    for book in rounds:
        _require(type(book) is dict and book.keys() == _SHEETS.keys())
        totals = {"original": Counter(), "target": Counter()}
        for key, pairs in pairings.items():
            sheet = book[key]
            _require(type(sheet) is dict and sheet.keys() == {str(i) for i in range(1, 16)})
            for page, (index, edit) in enumerate(pairs, 1):
                totals["target" if edit else "original"].update(_grade(_key(index, edit), sheet[str(page)]))
        results.append(totals)
    agreements = sum(rounds[0][k][p] == rounds[1][k][p] for k in pairings for p in rounds[0][k])
    return {
        "sheets": _SHEETS.copy(),
        "paired_worlds": len(task._WORLD),
        "agreements": agreements,
        "rounds": results,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("sheets", "answers", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        results = measure(args.sheets, holmes_io.parse_json(holmes_io.read_payload(args.answers)))
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(results, sort_keys=True, indent=2) + "\n")
    except Exception:  # noqa: BLE001 - suppress submissions, paths and tool outputs
        parser.exit(2, "Cannot verify cart reader trial.\n")


if __name__ == "__main__":
    main()
