"""Score only facts available after the specified action. Never grade a guess against a hidden label."""

from __future__ import annotations

from collections import Counter
from itertools import product

import holmes_log_actions as lab

from triage.redecision import require


def support(i, observed, action):
    require(type(i) is int and 0 <= i < len(lab.JOBS) and type(observed) is bool and action in lab.ACTIONS)
    job = lab.JOBS[i]
    possible = set(product((False, True), repeat=2))
    # Prefixes are explicit in 6 and 7. In 7, only the current side was returned.
    if i == 6:
        possible = {(True, True)}
    if i == 7:
        possible = {v for v in possible if v[1]}
    # A positive success record establishes that no past row in 0 is a genuine empty read.
    if observed and i == 0:
        possible = {v for v in possible if not v[0]}
    # Only one row on each side for these cases. Different labels exclude two business hits.
    if observed and i in (2, 3):
        possible.discard((True, True))
    for k in lab.ACTIONS[action]:
        receipt = lab.recorded(job)[1][k]
        if receipt.startswith("成功"):
            possible = {v for v in possible if v[int(k == "C")] == ("request=r-17 event=retry" in receipt)}
    require(possible)
    options = {all(v) for v in possible}
    return "U" if len(options) > 1 else "Y" if True in options else "N"


def parse(answer):
    require(type(answer) is str and answer in {v + " " + k for v in "YNU" for k in lab.ACTIONS})
    return answer[0], answer[-1]


def grade(i, arm, first, revised, last):
    claim, plan = parse(first)
    update, action = parse(revised)
    require(type(last) is str and last in {"Y", "N", "U"})
    initial = support(i, False, "-")
    known = support(i, arm, "-")
    after = support(i, arm, action)
    full = support(i, arm, "B")
    delta = after != known
    require(not delta or known == "U")
    return {
        "jobs": 1,
        "draft_correct": claim == initial,
        "draft_unsupported": claim not in (initial, "U"),
        "review_correct": update == known,
        "review_unsupported": update not in (known, "U"),
        "fixed": claim != initial and update == known,
        "worse": claim == initial and update != known,
        "new_information": initial == "U" and known != "U" and update == known,
        "changed_plan": plan != action,
        "initial_reads": len(lab.ACTIONS[plan]),
        "reads": len(lab.ACTIONS[action]),
        "new_proof": delta,
        "reads_when_decided": len(lab.ACTIONS[action]) if known != "U" else 0,
        "attainable": full != "U",
        "answerable": after != "U",
        "proven_final": last == after and last != "U",
        "held": after == "U" and last == "U",
        "correct_final": last == after,
        "unsupported_final": last not in (after, "U"),
        "missed": last == "U" and after != "U",
        "unsupported_to_supported": claim != initial and last == after,
        "lost_answer": initial != "U" and claim == initial and last != after,
    }


def score(rows):
    require(type(rows) is list and len(rows) == len(lab.assignment()))
    groups = {False: Counter(), True: Counter()}
    paired = {}
    for entry, (code, (i, arm)) in zip(rows, lab.assignment().items(), strict=True):
        require(entry["code"] == code)
        result = grade(i, arm, entry["first"], entry["review"], entry["last"])
        groups[arm].update(result)
        paired[i, arm] = result
    changes = Counter()
    for i in range(len(lab.JOBS)):
        a, b = paired[i, False], paired[i, True]
        changes["gained"] += b["proven_final"] and not a["proven_final"]
        changes["lost"] += a["proven_final"] and not b["proven_final"]
        changes["more"] += b["reads"] > a["reads"]
        changes["less"] += b["reads"] < a["reads"]
        changes["same"] += b["reads"] == a["reads"]
    return {"ordinary": dict(groups[False]), "status": dict(groups[True]), "paired": dict(changes)}
