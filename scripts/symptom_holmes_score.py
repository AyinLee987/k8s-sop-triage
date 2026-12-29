"""R238. Score actions on all transferred reports before consulting whole-answer grades."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from scripts import history_cross_score as historical
from scripts import symptom_holmes as hm

h, need, cross, prior = hm.h, hm.need, hm.cross, historical.prior
DOC = prior.ROOT / "SYMPTOM_HOLMES.json"
DIGEST = "8a436da3294ed8beaba3e859bc159c60c12e47440127bf81d0a0708071e8b583"
ARMS = ("O", "R", "E", "A1", "A2", "B1", "B2", "C1", "C2", "Q1", "Q2")


def groups():
    slots = hm.eligible()
    return {
        p: {s for s in slots if s.startswith(cross.FORMAL) == flag}
        for p, flag in [("formal", True), ("pilot", False)]
    }


def categories():
    ref = cross.old.reference()
    real = historical.matches()
    early = {p for p, (_, tag, _) in ref.items() if tag == "early"}
    other = ref.keys() - real - early
    need(not real & early and [len(x) for x in (real, early, other)] == [8, 4, 6])
    return {"real": real, "early": early, "other": other}


def decisions(data):
    slots = hm.eligible()
    jobs = hm.design()
    need(jobs.keys() == data.keys())
    prior.cost(data)
    plans = {}
    for s, row in cross.routes().items():
        plans[s] = (
            {"O": [], "R": row["B"], "E": row["E"]}
            if slots[s]
            else {a: [] for a in ARMS}
        )
    shifted = []
    for k, (s, a, rep) in jobs.items():
        mark = data[k]["marks"]
        move = None
        corrected = False
        if mark is not None:
            need(type(mark) is dict and mark.keys() == {"move", "quotes", "shifted"})
            corrected = mark["shifted"]
            need(type(corrected) is bool and (not corrected or a == "C"))
            move = hm.number.review.validate(
                slots[s], a, {f: mark[f] for f in ("move", "quotes")}
            )
        if corrected:
            shifted.append(k)
        plans[s][a + str(rep)] = None if corrected else move
        if a == "C":
            plans[s]["Q" + str(rep)] = move
    need(all(row.keys() == set(ARMS) for row in plans.values()))
    return plans, shifted


def outcomes(plans, group, arm):
    def classify(s, i):
        action = plans[s][arm]
        if action is None:
            return "invalid"
        return "moved" if i in action else "kept"

    result = {}
    for category, positions in categories().items():
        keys = sorted(p for p in positions if p[0] in group)
        result[category] = dict(Counter(classify(*k) for k in keys))
    indices = cross.old.reference()
    result["lost"] = sorted(
        indices[k][0]
        for k in categories()["real"]
        if k[0] in group and classify(*k) == "moved"
    )
    result["moved"] = sorted(
        indices[k][0] for k in indices if k[0] in group and classify(*k) == "moved"
    )
    result["invalid"] = sum(plans[s][arm] is None for s in group)
    return result


def summarize(data):
    plans, shifted = decisions(data)
    jobs = hm.design()
    return {
        "cost": {
            arm: prior.cost({k: data[k] for k, (_, a, _) in jobs.items() if arm == a})
            for arm in "ABC"
        },
        "shifted": shifted,
        "outcomes": {
            p: {a: outcomes(plans, group, a) for a in ARMS}
            for p, group in groups().items()
        },
    }


def recover(folder):
    data = hm.execute(folder)
    papers = hm.sources()
    plans, _ = decisions(data)
    actions = {s: {a: m or [] for a, m in row.items()} for s, row in plans.items()}
    actual, skipped = cross.preflight(papers, actions)
    need(not skipped and actual == actions)
    for s, row in actual.items():
        for move in row.values():
            text = cross.paper_text(papers[s], move)
            if move:
                need(text == hm.number.review.revised(papers[s], move))
    return data


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return summarize(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path)
    args = parser.parse_args()
    if args.runs:
        need(recover(args.runs.resolve()) == h.get(DOC))
    print(h.encode(check()))
