"""R282. Compare each footprint in the final active list and in blind V4 grades."""

from __future__ import annotations

from collections import Counter

from scripts import impact_register_score as prior
from scripts import impact_whole as q
from scripts import summary_transfer
from scripts import symptom_joint_score as joint

h, need = q.h, q.need
DOC = prior.DOC.with_name("IMPACT_WHOLE.json")
DIGEST = "dfe31f4b09d2677a40a887f61a711918d15295f5822dade8d86a6d077387b8a8"


def classify(rows):
    jobs = q.design("review")
    need(jobs.keys() == rows.keys())
    choices = {}
    for j, (k, a, r) in jobs.items():
        x = rows[j]["marks"]
        need((x is None) == bool(rows[j]["issue"]))
        action = "missing"
        if x is not None:
            parts = x["evidence"]
            need(len(parts) == 1 and parts[0][0] == 2)
            action = prior.prior.before.state(parts[0][1:])
        choices[k, a, r] = action
    out = {"untouched": set(), "all": set(q.split.labels())}
    for a in q.ARMS:
        for r in (1, 2):
            out[a + str(r)] = {
                k for k in q.split.labels() if choices[k, a, r] == "outside"
            }
        out[a + "Both"] = out[a + "1"] & out[a + "2"]
    return out, choices


def all_grades(rows):
    archived = q.old.pairings(q.old.check()["trial"])
    marks = {
        (k, "original"): v for k, v in archived.items() if k not in q.split.labels()
    }
    jobs = q.design("grade")
    need(jobs.keys() == rows.keys())
    for j, (k, version, r) in jobs.items():
        v = rows[j]["marks"]
        need((v is None) == bool(rows[j]["issue"]))
        if v is not None:
            joint.prior.judge(q.split.labels()[k][:4], v["v4"])
        marks.setdefault((k, version), [None, None])[r - 1] = v
    need(len(marks) == 80)
    scored = {
        (k, v): q.old.pair_flags(q.w.design()[k][0].startswith("FL04"), pair)
        for (k, v), pair in marks.items()
    }
    old = {
        k: q.old.pair_flags(q.w.design()[k][0].startswith("FL04"), pair)
        for k, pair in archived.items()
    }
    different = {}
    for k in q.split.labels():
        for r in (0, 1):
            v = marks[k, "original"][r]
            if (v["v4"] if v else None) != archived[k][r]["v4"]:
                different.setdefault(k, []).append(r + 1)
    return scored, old, different


def group_effect(edits, scores, cpu, duplicates, keys):
    need(edits <= keys)
    chosen = {k: scores[k, "annex" if k in edits else "original"] for k in keys}
    passed = {k for k, v in chosen.items() if "passed" in v}
    base = {k for k in keys if "passed" in scores[k, "original"]}
    complete = {
        k
        for k, v in chosen.items()
        if "graded" in v and "graded" in scores[k, "original"]
    }
    lost = edits & cpu
    return {
        "pass": sorted(passed),
        "strict": sorted(k for k, v in chosen.items() if "strict" in v),
        "missing": sorted(k for k, v in chosen.items() if "grade_missing" in v),
        "gain": sorted((passed - base) & complete),
        "regression": sorted((base - passed) & complete),
        "changed": sorted(edits),
        "cpu_removed": sorted(lost),
        "cpu_service_absent": sorted(lost - duplicates),
        "cpu_still_scored": sorted(k for k in lost if "frontend_correct" in chosen[k]),
        "payment_removed": sorted(edits - cpu),
    }


def combine(panels):
    strategies, choices = classify(panels["review"])
    scores, old, diff = all_grades(panels["grade"])
    cases = q.split.labels()
    cpu = {k for k, v in cases.items() if v.startswith("FL04")}
    payment = cases.keys() - cpu
    records = summary_transfer.check()["rows"]["new"]
    duplicates = {k for k in cpu if records[k]["secondary"][0]["state"] == "duplicated"}
    need(len(cpu) == 24 and len(payment) == 8 and len(duplicates) == 1)
    results = {
        name: group_effect(v, scores, cpu, duplicates, set(old))
        for name, v in strategies.items()
    }
    counts = {
        a: [
            {
                g: dict(Counter(choices[k, a, r] for k in ix))
                for g, ix in (("cpu", cpu), ("payment", payment))
            }
            for r in (1, 2)
        ]
        for a in q.ARMS
    }
    return {
        "results": results,
        "counts": counts,
        "drift": diff,
        "prior_passed": sorted(k for k, v in old.items() if "passed" in v),
        "issues": {
            k: dict(Counter(v["issue"] for v in rows.values()))
            for k, rows in panels.items()
        },
    }


def cross_case():
    # Reuse reviewed versions of the three original FV08 answers only.
    original = prior.check()["score"]["groups"]
    raw = h.get(joint.DOC)
    need(h.digest(raw) == joint.DIGEST)
    ids, ratings = joint.read(raw)
    keys = q.reg.last.q.FV08
    need(all(ids[k] == "FV08" for k in keys))
    result = {}
    for k in keys:
        picks = {"untouched": (), "all": (2, 3)}
        for a, b in (("plain", "plain"), ("natural", "no")):
            for rep in (1, 2):
                picks[b + str(rep)] = tuple(
                    i
                    for i, group in ((2, "advertising"), (3, "FV08"))
                    if original[group][a]["old"]["paired"][k][rep - 1] == "outside"
                )
            picks[b + "Both"] = tuple(i for i in picks[b + "1"] if i in picks[b + "2"])
        result[k] = {}
        for name, move in picks.items():
            pair = [ratings[k, move, r] for r in (1, 2)]
            result[k][name] = {
                "moved": list(move),
                "passed": all(x is not None and x["success"] for x in pair),
            }
    return result


def score(panels):
    return {**combine(panels), "fv08": cross_case()}


def recover(root):
    panels = q.execute(root)
    folder = root / "whole282a"
    return {
        "panels": panels,
        "score": score(panels),
        "usage": {
            k: prior.prior.before.costs.costs(folder / k, v) for k, v in panels.items()
        },
    }


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and score(data["panels"]) == data["score"])
    return data


def verify_quotes(root):
    """Check if V4's evidence still occurs in the explanation after removing a cause."""
    data = check()
    need(data["panels"] == q.execute(root))
    _, answers = q.w.answers(root)
    edits = data["score"]["results"]["all"]
    votes = Counter()
    for j, (k, version, _) in q.design("grade").items():
        if version != "annex" or k not in edits["cpu_removed"]:
            continue
        folder = root / "whole282a" / "grade" / j
        read = h.decode((folder / "events.jsonl").read_bytes(), folder, False)["result"]
        quote = read["v4"]["causes"][0]["quote"]
        paper = q.contrasted(answers[k])["annex"]
        obj, status = q.w.diagnosis_block(paper)
        need(status == "complete" and quote and quote in answers[k])
        if k in edits["cpu_service_absent"]:
            need(quote in obj["explanation"] and k in edits["cpu_still_scored"])
            votes["explanation"] += 1
        else:
            need(k == "027" and k not in edits["cpu_still_scored"])
            votes["duplicate"] += 1
    return dict(votes)
