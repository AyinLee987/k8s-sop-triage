"""Score paired R235 decisions separately from downstream V4 grades."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from scripts import history_revision_score as prior
from scripts import secondary_audit as literal
from scripts import symptom_review as r
from triage.holmes_io import diagnosis_block

h, need, edit = r.h, r.need, r.t.edit
DOC = prior.ROOT / "SYMPTOM_REVIEW.json"
DIGEST = "215b2302d26eca7323fe0ccb655e7b46579eb8cf9b40f2d30a47999f5c40fb9e"
ARMS = ("O", "R", "A1", "A2", "B1", "B2", "C1", "C2")


def targets():
    labels, old, eligible, _ = prior.assignment()
    fresh = r.previous.base.identities()
    slots = {"H" + s: ix for s, ix in eligible.items()}
    slots.update(
        {"N" + s: [2, 3] if c == "FV08" else [] for s, (c, _) in fresh.items()}
    )
    cats = {
        "real": {("H" + s, 2) for s in r.form.CPU},
        "history": {("H" + s, i) for s, i in prior.TARGET},
        "wait": {
            ("H" + s, i) for (s, i), (_, group) in labels.items() if group == "wait"
        },
        "uncertain": {("H17", 2)},
        "fresh": {(s, i) for s, ix in slots.items() if s.startswith("N") for i in ix},
    }
    need(len(old) == 36 and len(fresh) == 6)
    need(
        cats["real"]
        == {("H" + s, i) for (s, i), (flag, _) in labels.items() if flag == "0"}
    )
    need([len(positions) for positions in cats.values()] == [6, 7, 5, 1, 6])
    need(set().union(*cats.values()) == {(s, i) for s, ix in slots.items() for i in ix})
    return slots, cats


def validate(ix, arm, marks):
    if marks is None:
        return None
    need(type(marks) is dict and marks.keys() == {"move", "quotes"})
    move = edit.inspect(ix, {"move": marks["move"]})
    need(move == marks["move"] and type(marks["quotes"]) is list)
    quotes = marks["quotes"]
    expect = ix if arm == "C" else []
    need(len(quotes) == len(expect))
    for i, q in zip(expect, quotes, strict=True):
        need(type(q) is list and len(q) == 5 and type(q[0]) is int and q[0] == i)
        for pair in q[1:3]:
            need(
                type(pair) is list
                and len(pair) == 2
                and all(type(v) is int for v in pair)
            )
            need(pair[0] >= 0 and 5 <= pair[1] - pair[0] <= 160)
        for v, k in zip(q[3:], ("period", "link"), strict=True):
            need(v in r.ITEM["properties"][k]["enum"])
    return move


def decisions(data):
    slots, _ = targets()
    need(data.keys() == {"literal", "models", "sign"} and data["sign"] == r.SIGN)
    rows = data["models"]
    jobs = r.plan(slots)
    need(rows.keys() == jobs.keys() and data["literal"].keys() == slots.keys())
    prior.cost(rows)
    out = {}
    for s, ix in slots.items():
        simple = data["literal"][s]
        need(edit.inspect(ix, {"move": simple}) == simple)
        out[s] = {"O": [], "R": simple} if ix else {a: [] for a in ARMS}
    for k, (s, a, rep) in jobs.items():
        out[s][a + str(rep)] = validate(slots[s], a, rows[k]["marks"])
    need(all(row.keys() == set(ARMS) for row in out.values()))
    return out


def revised(paper, move):
    ids = move or []
    text = edit.materialize(paper, ids)
    if not ids:
        need(text == paper["answer"])
        return text
    original, state = diagnosis_block(paper["answer"])
    keep = [v for i, v in enumerate(paper["list"], 1) if i not in ids]
    need(
        state == "complete"
        and diagnosis_block(text) == ({**original, "root_causes": keep}, "complete")
    )
    need(text.count(edit.NOTE) == 1)
    annex = text.split(edit.NOTE, 1)[1].split("```", 1)[0]
    for i in ids:
        row = paper["list"][i - 1]
        need(row["role"] == "secondary")
        fields = h.encode({k: v for k, v in row.items() if k != "role"})
        need(f"原清单第 {i} 项原始记录（已撤回归类） " + fields in annex)
    return text


def recover(lab, fresh, base):
    rows = r.execute(lab, fresh, base)
    papers = r.sources(lab, fresh)
    slots, _ = targets()
    need({s: edit.secondaries(p) for s, p in papers.items()} == slots)
    simple = {
        s: [i for i in ix if literal.rule(papers[s]["list"][i - 1]["explains"])]
        for s, ix in slots.items()
    }
    data = {"sign": r.SIGN, "literal": simple, "models": rows}
    for s, row in decisions(data).items():
        for move in row.values():
            revised(papers[s], move)
    return data


def outcome(routes, arm, cats):
    moves = {s: row[arm] for s, row in routes.items()}

    def classify(s, i):
        if moves[s] is None:
            return "invalid"
        return "moved" if i in moves[s] else "kept"

    counts = {
        name: dict(Counter(classify(s, i) for s, i in pairs))
        for name, pairs in cats.items()
    }
    return {
        "fv08_both": sorted(
            s for s in {s for s, _ in cats["fresh"]} if moves[s] == [2, 3]
        ),
        "h22": moves["H22"] == [3],
        "invalid": sorted(s for s, m in moves.items() if m is None),
        "lost": sorted(s for s, i in cats["real"] if classify(s, i) == "moved"),
        "missed": sorted(
            [s, i] for s, i in cats["history"] if classify(s, i) == "kept"
        ),
        "positions": counts,
    }


def summarize(data):
    routes = decisions(data)
    slots, cats = targets()
    rows = data["models"]
    costs = {
        a: prior.cost(
            {k: rows[k] for k, (_, arm, _) in r.plan(slots).items() if arm == a}
        )
        for a in r.ARMS
    }
    return {"cost": costs, "outcomes": {a: outcome(routes, a, cats) for a in ARMS}}


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return summarize(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("lab", "fresh", "runs"):
        parser.add_argument("--" + option, type=Path)
    args = parser.parse_args()
    if any(vars(args).values()):
        need(all(vars(args).values()))
        need(recover(args.lab, args.fresh, args.runs) == h.get(DOC))
    print(h.encode(check()))
