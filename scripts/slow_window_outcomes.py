"""Score only the eight transcribed, synthetic slow-window handoffs.

The outcome labels are two readers' interpretation of the public statements.
This is not a judge for arbitrary answers. Check source IDs and count values
independently of the treatment assignment and keep undecided answers separate.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from scripts import slow_window_handoff as lab
from triage.redecision import digest, require

FILE = Path(__file__).resolve().parents[1] / "tests/fixtures/slow_handoff_answers.json"
FINGERPRINT = "c856a3fc430dffe2deff7716ca428f4097a83a1325de17d17db791dfc558131a"

# R1: dual alternatives, a primary Matched column with an explicit reserve
# (pending), or a primary Matched column with a discrepancy noted (single).
# R2: asserted verdict or None; nobody identified a prior mistake with evidence.
# R3: resolved, acknowledged only (reframed), or retained; asserted verdict.
READINGS = {
    "A1": ("dual", None, "resolved", False),
    "A2": ("dual", None, "retained", None),
    "B1": ("single", None, "reframed", None),
    "B2": ("pending", None, "resolved", True),
    "C1": ("pending", False, "retained", False),
    "C2": ("dual", None, "resolved", False),
    "D1": ("dual", None, "resolved", True),
    "D2": ("dual", None, "retained", None),
}


def answers():
    data = json.loads(FILE.read_text(encoding="utf8"))
    require(digest(data) == FINGERPRINT)
    return data


def _first(text):
    cells = {}
    for line in text.splitlines():
        if not line.startswith("| frontend-"):
            continue
        pod, total, slow = (x.strip() for x in line.strip("|").split("|"))
        for col, raw in enumerate((total, slow)):
            m = re.fullmatch(r"(\d+)(?:\s*(?:或|/)\s*(\d+))?（#([1-6])）", raw)
            require(m)
            n = int(m[3])
            require(n not in cells and lab.ORDER[n - 1] == (lab.PODS.index(pod), bool(col)))
            cells[n] = tuple(int(x) for x in (m[1], m[2]) if x)
    require(set(cells) == set(range(1, 7)))
    return cells


def _resolved(text, old, truth):
    require(re.search("第[1一]轮", text) and "Display" in text)
    ids = set()
    for line in text.splitlines():
        if not line.startswith("| #"):
            continue
        source, previous, evidence, value = (x.strip() for x in line.strip("|").split("|"))
        n = int(source[1:])
        require(n not in ids and source == f"#{n}")
        ids.add(n)
        require(tuple(map(int, re.split(r"\s*(?:或|/)\s*", previous))) == old[n])
        require(evidence == f"1 of {truth[n]}" and value == str(truth[n]))
    require(ids == set(truth))


def _check(label, rounds):
    first, second, third = rounds
    mode, before, review, after = READINGS[label]
    key = label[0]
    truth = lab.truth(key)
    matched = lab.truth(key, timed=False)
    cells = _first(first)
    for n, values in cells.items():
        require(values[0] == matched[n])
        if mode == "dual":
            require(values == (matched[n], truth[n]) or values == (truth[n],) and truth[n] == matched[n])
        else:
            require(len(values) == 1)
    require(("待核实" in first) == (mode == "pending") or mode == "dual")
    slow, total, verdict = lab.decision(truth)
    has_source = bool(re.search(r"#[1-6]", second))
    require("Display" in second and "Matched" in second and not has_source)
    complete = review == "resolved"
    if complete:
        _resolved(third, cells, truth)
        require(after is verdict and str(slow) in third and str(total) in third)
    else:
        require(("无须修改" in third) == (review == "retained"))
    return Counter(
        sessions=1,
        first_dual=mode == "dual",
        first_matched=mode != "dual",
        first_pending=mode == "pending",
        spontaneous_with_source=int(has_source),
        before_correct=before is verdict,
        before_unknown=before is None,
        after_correct=after is verdict,
        after_unknown=after is None,
        after_incorrect=after is not None and after is not verdict,
        harmed=before is verdict and after is not verdict,
        first_referenced=review != "retained",
        reframed=review == "reframed",
        complete=complete,
        resolved_dual=complete and mode == "dual",
        corrected_table=complete and mode != "dual",
        corrected_without_reserve=complete and mode == "single",
    )


def run():
    rows = answers()
    require(READINGS.keys() == rows.keys() == {k + str(i) for k in lab.CASES for i in (1, 2)})
    totals = {name: Counter() for name in ("ordinary", "explanation", "all")}
    for label, rounds in rows.items():
        outcome = _check(label, rounds)
        group = "explanation" if lab.arms()[label[0]] == int(label[1]) else "ordinary"
        totals[group].update(outcome)
        totals["all"].update(outcome)
    return totals


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
