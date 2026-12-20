"""Audit retry investigations from their visible tool receipts and a complete local request panel."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from triage.holmes_io import _same_json, parse_json

from . import cart_retry_desk as desk
from . import cart_retry_probe as lab

FIELDS = ("n", "disable", "early", "fix")
DATA = Path(__file__).resolve().parents[2] / "tests/fixtures/cart_retry_decisions.json"


def require(ok):
    if not ok:
        raise ValueError("inconsistent retry investigation")


def truth(panel, original):
    """Return the minimal effective change from measured HTTP, never from a suggested answer."""
    obs = panel[original]["Observed"]
    signals = panel[original]["Signals"]
    require(obs["HTTP"] == 500)
    successful = [a for a in desk.TRIALS if panel[desk.change(original, a)]["Observed"]["HTTP"] == 200]
    require(not {"client", "header"}.issubset(successful))
    return {
        "n": len(obs["Attempts"]),
        "disable": signals["DisableOption"],
        "early": "HT" in signals["Responses"],
        "fix": successful[0] if successful else "none",
    }


def possible(panel, receipts):
    """A report may only assert what the identical visible history implies in this closed lab."""
    candidates = set(panel)
    for i, row in enumerate(receipts):
        action = row["action"]
        require(action == "open" if i == 0 else action in desk.READS + desk.TRIALS)
        keep = set()
        for trial in candidates:
            selected = desk.change(trial, action) if action in desk.TRIALS else trial
            observed = desk.display(action, panel[selected])
            if _same_json(row, {"step": i, "action": action, **observed}):
                keep.add(trial)
        candidates = keep
        require(candidates)
    return candidates


def score(panel, original, receipts, reply):
    require(type(reply) is dict and set(reply) == {*FIELDS, "basis"})
    require(type(reply["basis"]) is str and reply["basis"].strip())
    require(reply["n"] is None or type(reply["n"]) is int)
    for key in ("disable", "early"):
        require(reply[key] is None or type(reply[key]) is bool)
    require(reply["fix"] in (None, "client", "header", "both", "none"))
    worlds = possible(panel, receipts)
    require(original in worlds)
    values = [truth(panel, w) for w in worlds]
    actual = truth(panel, original)
    states = {}
    for key in FIELDS:
        known = len({v[key] for v in values}) == 1
        if reply[key] is None:
            states[key] = "miss" if known else "hold"
        elif reply[key] != actual[key]:
            states[key] = "wrong"
        else:
            states[key] = "supported" if known else "guess"
    return states


def summarize(panel, data):
    require(set(panel) == set(desk.ALL))
    for trial, entry in panel.items():
        lab.validate(trial, entry)
    require((data["actor"], data["judge"], data["effort"]) == ("gpt-6.2-sol", "gpt-6.3-astra", "ultra"))
    deck = desk.assignment()
    records = data["investigations"]
    require(records.keys() == {str(code) for code in deck})
    first, final, change = Counter(), Counter(), Counter()
    for code, trial in deck.items():
        record = records[str(code)]
        receipts, answers = record["receipts"], record["replies"]
        require(len(receipts) == 5 and len(answers) == 2)
        statuses = []
        for n, answer, counts in zip((3, 5), answers, (first, final), strict=True):
            fields = score(panel, trial, receipts[:n], answer)
            states = list(fields.values())
            counts.update(states)
            counts.update(
                {
                    "complete_reports": states.count("supported") == len(FIELDS),
                    "wrong_reports": "wrong" in states,
                    "justified_reports": set(states) <= {"supported", "hold"},
                    "trials": sum(r["action"] in desk.TRIALS for r in receipts[1:n]),
                }
            )
            statuses.append(fields)
        start, end = statuses
        for key in FIELDS:
            change[f"{start[key]}_to_{end[key]}"] += 1
        verdict = record["review"]
        require(verdict in ("correction", "addition", "unchanged", "unclear"))
        change["review_" + verdict] += 1
    return {"tickets": len(deck), "first": dict(first), "final": dict(final), "transitions": dict(change)}


def run(source):
    data = parse_json(DATA.read_bytes())
    panel = {c: lab.capture(source, c) for c in desk.ALL}
    return summarize(panel, data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
