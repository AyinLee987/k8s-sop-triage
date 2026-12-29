"""R237. Replay already-rejected secondary ordinals, with and without a global uniqueness check."""

from __future__ import annotations

import argparse
from pathlib import Path

from scripts import symptom_regrade_score as grades

g, h, need = grades.g, grades.h, grades.need
review, r = g.review, g.r
DOC = g.prior.ROOT / "SYMPTOM_NUMBERING.json"
DIGEST = "9d297351fcb0fc8cf6025a8893c6681a66a75001c559ed5553aed4afc483b56e"


def once(text, part):
    first = text.find(part)
    return first >= 0 and text.find(part, first + 1) < 0


def repair(paper, answer, method):
    """Accept only complete one-based secondary ordinals. Never shift a valid original."""
    need(method in ("P", "Q"))
    expected = r.t.edit.secondaries(paper)
    need(expected and expected == list(range(2, len(paper["list"]) + 1)))
    need(
        type(answer) is dict
        and answer.keys() == {"items"}
        and type(answer["items"]) is list
    )
    rows = answer["items"]
    need(len(rows) == len(expected))
    fixed = []
    for i, x in enumerate(rows, 1):
        need(type(x) is dict and type(x.get("index")) is int and x["index"] == i)
        fixed.append({**x, "index": i + 1})
    marks = r.mapped(paper, {"items": fixed})
    if method == "Q":
        target = next(
            line.split("用户反馈：", 1)[1]
            for line in paper["ticket"].splitlines()
            if "用户反馈：" in line
        )
        for x in fixed:
            need(once(target, x["target_quote"]))
            quote = x["impact_quote"]
            for i, entry in enumerate(paper["list"], 1):
                text = entry["explains"]
                need(once(text, quote) if i == x["index"] else quote not in text)
    return marks


def recover(lab, fresh, base):
    original = h.get(review.DOC)
    review.check()
    need(review.recover(lab, fresh, base) == original)
    papers = r.sources(lab, fresh)
    jobs = r.plan(review.targets()[0])
    updates = {"P": {}, "Q": {}}
    for k, (s, a, _) in jobs.items():
        if a != "C" or original["models"][k]["issue"] != "content":
            continue
        d = base / k
        raw = (d / "events.jsonl").read_bytes()
        answer = h.decode(raw, d, False)["result"]
        for method, records in updates.items():
            try:
                result = repair(papers[s], answer, method)
            except (ValueError, TypeError, KeyError, AttributeError):
                continue
            review.revised(papers[s], result["move"])
            records[k] = result
    return updates


def restored(updates):
    slots, cats = review.targets()
    original = h.get(review.DOC)
    plans = review.decisions(original)
    jobs = r.plan(slots)
    report = {}
    for k, marks in updates.items():
        need(k in jobs and marks is not None)
        s, a, rep = jobs[k]
        label = a + str(rep)
        need(
            a == "C"
            and original["models"][k]["issue"] == "content"
            and plans[s][label] is None
        )
        move = review.validate(slots[s], a, marks)
        plans[s][label] = move
        known = {
            i
            for i in slots[s]
            if (s, i) in cats["history"] | cats["real"] | cats["fresh"]
        }
        wrong = [
            i for i in sorted(known) if ((s, i) not in cats["real"]) != (i in move)
        ]
        report[k] = {
            "paper": s,
            "rep": rep,
            "wrong": wrong,
            "unknown": sorted(set(slots[s]) - known),
        }
    return plans, report


def paired(plans, marks, rep, p):
    out = {}
    for a in ("C1", "C2"):
        missing = [
            s
            for s, row in plans.items()
            if s.startswith(p) and (s, tuple(row[a] or []), rep) not in marks
        ]
        clean = {
            s: {k: m or [] for k, m in row.items()}
            for s, row in plans.items()
            if s not in missing
        }
        out[a] = {"absent": sorted(missing), **grades.compare(clean, marks, a, rep, p)}
    return out


def summarize(updates):
    need(updates.keys() == {"P", "Q"})
    need(
        all(k in updates["P"] and v == updates["P"][k] for k, v in updates["Q"].items())
    )
    review.check()
    grades.check()
    marks = grades.scores(h.get(grades.DOC))
    _, cats = review.targets()
    out = {}
    for method, restored_marks in updates.items():
        plans, report = restored(restored_marks)
        out[method] = {
            "recovered": report,
            "all_correct": sum(
                not row["wrong"] and not row["unknown"] for row in report.values()
            ),
            "outcomes": {a: review.outcome(plans, a, cats) for a in ("C1", "C2")},
            "reads": {
                p: [paired(plans, marks, rep, p) for rep in (1, 2)] for p in "NH"
            },
        }
    return out


def check():
    updates = h.get(DOC)
    need(h.digest(updates) == DIGEST)
    return summarize(updates)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    if args.root:
        root = args.root.resolve()
        need(
            recover(
                root.parent / "v4-all-1221", root / "isolated233", root / "symptom235a"
            )
            == h.get(DOC)
        )
    print(h.encode(check()))
