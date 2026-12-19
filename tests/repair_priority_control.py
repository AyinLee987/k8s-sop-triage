"""Post-hoc negative control: how much of the handoff can be solved without reading either error?"""

from __future__ import annotations

import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import repair_priority as trial


def _strip(packet):
    """No case ID, errors, initial expressions, response bodies, or hints from calls 1–4."""
    calls = packet["calls"]
    return {
        "service": packet["svc"],
        "expected": packet["ref"],
        "prefix_kinds": [call[1][0] for call in calls[:4]],
        "later": calls[4:],
    }


def decide(service, expected, later):
    """Choose a side from only the reference and the two (or three) later projections."""
    bindings = {
        ("S", ".spec.selector.app"): expected[0],
        ("S", ".spec.ports[0].port"): expected[1],
        ("E", ".ports[0].port"): expected[2],
    }
    seen = {}
    for n, kind, name, paths, values in later:
        if name != service:
            continue
        for path, value in zip(paths.values(), values, strict=True):
            key = kind, path
            if key not in bindings:
                continue
            if value != bindings[key]:
                return "D", [n], None
            seen[key] = n
    if missing := bindings.keys() - seen.keys():
        sides = {kind for kind, _ in missing}
        if len(sides) != 1:
            raise ValueError("one read is insufficient")
        return "U", [], next(iter(sides))
    return "M", sorted(set(seen.values())), None


def choose(stripped):
    initial, _, needed = decide(stripped["service"], stripped["expected"], stripped["later"])
    if not needed:
        return [initial, 0, 0]
    # This deliberately exploits the fixed pairing pattern in this trial.
    first, second = [n for n, kind in enumerate(stripped["prefix_kinds"], 1) if kind == needed]
    return [initial, first, second]


def run():
    inputs = {}
    for line in trial.packet("plain").splitlines()[2:]:
        key, data = line.split(" ", 1)
        inputs[key] = _strip(json.loads(data))
    choices = {k: choose(v) for k, v in inputs.items()}
    receipts = json.loads(trial.follow(choices).splitlines()[-1])
    answers = {}
    for k, v in inputs.items():
        later = v["later"] + ([receipts[k]] if receipts[k] else [])
        value, refs, _ = decide(v["service"], v["expected"], later)
        answers[k] = [value, refs]
    return {"choices": choices, "answers": answers}


def compare():
    control = run()
    counts = trial.evaluate(**control)
    votes = json.loads(
        (Path(__file__).parent / "fixtures/repair_priority_answers.json").read_text(encoding="utf8")
    )
    counts["identical_books"] = sum(control == votes[k] for k in trial.ARMS)
    return counts


if __name__ == "__main__":
    print(json.dumps(compare()))
