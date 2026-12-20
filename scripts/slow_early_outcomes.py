"""Recount only the frozen first-contact trial. Distinguish evidence from direction."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from scripts import slow_window_early as design
from scripts import slow_window_handoff as lab
from scripts import slow_window_outcomes as earlier
from triage.redecision import digest, require

FILE = Path(__file__).resolve().parents[1] / "tests/fixtures/slow_early_answers.json"
FINGERPRINT = "641e58b3386d1145b18f0581e11a580b747a496f42da2c29ef49932a5c042471"

# Whole-answer readings, independent of the treatment assignment. The frozen
# texts express one decision, two matching decisions, or no decision (None).
VERDICTS = {"A1": False, "A2": None, "B1": True, "B2": None, "C1": False, "C2": False, "D1": True, "D2": True}


def answers():
    data = json.loads(FILE.read_text(encoding="utf8"))
    require(digest(data) == FINGERPRINT)
    return data


def _table(text, truth, matched):
    normalized = re.sub(r"待核实，Matched (\d+)，Display (\d+)（#([1-6])）", r"\1 / \2（#\3）", text)
    cells = earlier._first(normalized)
    clear = sum(set(values) == {truth[n]} for n, values in cells.items())
    if clear == len(truth):
        return "exact", clear
    if all(values == (matched[n],) for n, values in cells.items()):
        require("无法确认" in text)
        return "reserved", clear
    for n, values in cells.items():
        require(values == (matched[n], truth[n]) or values == (truth[n],) and truth[n] == matched[n])
    return "dual", clear


def _ratios(text):
    direct = re.findall(r"(\d+) / (\d+) = |慢完成数 (\d+)，完成总数 (\d+)，", text)
    alternatives = re.findall(r"\| (\d+) \| (\d+) \| [\d.]+% \|", text)
    require((len(direct), len(alternatives)) in {(1, 0), (0, 2)})
    return [tuple(int(x) for x in row if x) for row in direct + alternatives]


def _check(label, rounds):
    first, second = rounds
    truth, matched = lab.truth(label[0]), lab.truth(label[0], timed=False)
    mode, clear = _table(first, truth, matched)
    slow, total, verdict = lab.decision(truth)
    pairs = _ratios(second)
    complete = pairs == [(slow, total)]
    require(complete or pairs == [lab.decision(matched)[:2], (slow, total)])
    directions = {s * 20 > t for s, t in pairs}
    stated = VERDICTS[label]
    require(stated is (next(iter(directions)) if len(directions) == 1 else None))
    return Counter(
        sessions=1,
        cells=len(truth),
        unique_correct_cells=clear,
        complete_table=int(mode == "exact"),
        dual_table=int(mode == "dual"),
        reserved_primary=int(mode == "reserved"),
        complete_decision=int(complete and stated is verdict),
        direction_only=int(not complete and stated is verdict),
        undecided=int(stated is None),
        incorrect=int(stated is not None and stated is not verdict),
    )


def run():
    data = answers()
    require(data.keys() == design.FROZEN.keys() == VERDICTS.keys())
    totals = {"ordinary": Counter(), "explanation": Counter(), "paired": Counter()}
    for key, which in design.assignment().items():
        guided = key + str(which)
        plain = key + str(3 - which)
        a = _check(plain, data[plain])
        b = _check(guided, data[guided])
        totals["ordinary"].update(a)
        totals["explanation"].update(b)
        for metric in ("complete_table", "complete_decision"):
            result = {1: "gain", -1: "loss", 0: "tie"}[b[metric] - a[metric]]
            totals["paired"][metric + "_" + result] += 1
    return totals


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
