"""Grade a two-pass checkout decision by the same visible rows in both passes."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from experiments.business.recovery_tasks import CHECKLIST, _require, digest
from triage import holmes_io

_TASKS = "06b17f49c29b5745a3b549f7a6c0e0687d0dcdfb464a528fec27aa684b580163"
_FROZEN = "b12689abd457c749b08e0ffe4b645a344fdef7b0a5666b2c089e67611836c222"
_FIXTURE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "checkout_decisions.json"

ACTIONS = ("X", "W", "XW")
CHOICES = (*ACTIONS, "N", "U")


def _evidence(case, action, need):
    missing = []
    passing = []
    for mapping in case["map"]:
        line = mapping[action]
        rejected, times, own = case["rows"][line - 1]
        base = case["rows"][mapping["base"] - 1][2]
        short = "X" in action and case["x"] == "R"
        valid = (rejected <= 80 if short else rejected >= 180) and own == ([0] * 3 if "W" in action else base)
        if not valid:
            missing.append(line)
        elif sum(ms <= 80 for ms in times) < need:
            return f"-{line}"
        else:
            passing.append(line)
    if missing:
        return f"?{missing[0]}"
    return "+".join(map(str, passing))


def reference(case, need):
    _require(need in (2, 3) and len(case["map"]) == 2 and case["x"] in ("R", "B"))
    supports = [_evidence(case, action, need) for action in ACTIONS]
    choice = "N"
    for action, proof in zip(ACTIONS, supports, strict=True):
        if not proof.startswith("-"):
            choice = "U" if proof.startswith("?") else action
            break
    return [choice, *supports]


def _state(answer, expected):
    _require(type(answer) is list and len(answer) == 4 and all(type(v) is str for v in answer))
    _require(answer[0] in CHOICES)
    if answer[0] == expected[0]:
        if answer != expected:
            return "citation"
        return "hold" if expected[0] == "U" else "supported"
    if expected[0] == "U":
        return "overclaim"
    return "abstain" if answer[0] == "U" else "wrong"


def _count(rows):
    totals = Counter()
    transitions = Counter()
    for a, b, truth in rows:
        old, new = _state(a, truth), _state(b, truth)
        transitions[old + "_" + new] += 1
        totals["questions"] += 1
        totals["concrete_truth"] += truth[0] != "U"
        totals["initial_wrong_concrete"] += old == "wrong"
        totals["initial_right_choice"] += a[0] == truth[0]
        totals["final_right_choice"] += b[0] == truth[0]
        totals["initial_exact"] += a == truth
        totals["final_exact"] += b == truth
        totals["choice_fixed"] += a[0] != truth[0] and b[0] == truth[0]
        totals["choice_lost"] += a[0] == truth[0] and b[0] != truth[0]
        totals["fixed"] += old == "wrong" and new == "supported"
        totals["lost"] += old == "supported" and new == "wrong"
        totals["citation_only"] += old == "citation" and b == truth
        totals["new_evidence_error"] += a == truth and new == "citation"
        totals["overclaim_retracted"] += old == "overclaim" and new == "hold"
        totals["abstention_resolved"] += old == "abstain" and new == "supported"
    totals["net"] = totals["fixed"] - totals["lost"]
    return {**totals, "transitions": dict(transitions)}


def score(books, replies):
    _require(len(books) == 3 and replies.keys() == {"first", "second"})
    _require(all(len(batch) == 6 for batch in replies.values()))
    groups = {"checklist": [], "review": []}
    paired = {}
    for i in range(6):
        group = books[i % 3]
        first, second = (replies[k][i] for k in ("first", "second"))
        _require(first.keys() == second.keys() == group.keys())
        arm = "checklist" if i + 1 in CHECKLIST else "review"
        for label, case in group.items():
            _require(all(type(a[label]) is list and len(a[label]) == 2 for a in (first, second)))
            for j in (0, 1):
                expected = reference(case, j + 2)
                pair = first[label][j], second[label][j], expected
                groups[arm].append(pair)
                paired.setdefault((i % 3, label, j), {})[arm] = tuple(_state(a, expected) for a in pair[:2])
    shared = Counter(shared_wrong=0, only_review=0, only_checklist=0, both=0, neither=0)
    for sample in paired.values():
        if sample["review"][0] == sample["checklist"][0] == "wrong":
            shared["shared_wrong"] += 1
            left = sample["review"][1] == "supported"
            right = sample["checklist"][1] == "supported"
            shared[
                "both"
                if left and right
                else "only_review"
                if left
                else "only_checklist"
                if right
                else "neither"
            ] += 1
    return {
        "arms": {
            arm: {"all": _count(rows), "majority": _count(rows[::2]), "whole": _count(rows[1::2])}
            for arm, rows in groups.items()
        },
        "paired": dict(shared),
    }


def replay():
    data = holmes_io.parse_object(_FIXTURE.read_text(encoding="utf8"))
    frozen = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    _require(hashlib.sha256(frozen).hexdigest() == _FROZEN)
    _require(digest(data["books"]) == _TASKS)
    return score(data["books"], data["answers"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    text = json.dumps(replay(), sort_keys=True, indent=2)
    if args.out:
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
