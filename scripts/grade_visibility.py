"""R270. Contrast active batch objects with the exact spans of existing full-report grades."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from scripts import symptom_joint_score as joint
from triage import holmes_io as io
from triage import trajectory

j, need, h = joint.j, joint.need, joint.h
grade = joint.prior.grader
NOTE = j.g.review.edit.NOTE
DOC = joint.DOC.with_name("GRADE_VISIBILITY.json")
DIGEST = "bc1a276916ca83b8b9d3ae1328e767d1d3de6ae5c35cea1b7f051c159f324859"


def targets():
    by_id = {("H" + s, 2): v for s, v in j.g.r.form.CPU.items()}
    by_id.update(j.hg.symptom.historical.MATCH)
    labels = j.prev.score.previous.archive()[-1]
    need(len(by_id) == 14 and by_id.keys() == {k for k, v in labels.items() if not v})
    return by_id


def paths():
    where = j.prev.locations()
    for k, (s, m, r) in j.design().items():
        key = s, tuple(m), r
        need(key not in where)
        where[key] = Path("joint246a") / k
    need(len(where) == 274 and len(set(where.values())) == 274)
    return where


def fields(answer):
    """Walk the exact serialized top-level values. No reformatting before matching."""
    obj, status = io.diagnosis_block(answer)
    need(status == "complete" and io.valid_batch_claims(obj["root_causes"]))
    text = answer.strip()
    span = io.json_fence(text)
    need(span is not None)
    marker = text.rfind("\x60\x60\x60", 0, span.body_start)
    need(marker >= 0)
    start = text.find(NOTE, 0, marker)
    need(text.count(NOTE) == int(start >= 0))
    segments = {"body": (0, start if start >= 0 else marker)}
    if start >= 0:
        segments["annex"] = (start, marker)
    dec = json.JSONDecoder()

    def space(p):
        while p < len(text) and text[p].isspace():
            p += 1
        return p

    p = space(span.body_start)
    need(text[p] == "{")
    p = space(p + 1)
    for n, field in enumerate(obj):
        if n:
            need(text[p] == ",")
            p = space(p + 1)
        key, end = dec.raw_decode(text, p)
        p = space(end)
        need(key == field and key not in segments and text[p] == ":")
        p = space(p + 1)
        value, end = dec.raw_decode(text, p)
        need(value == obj[key])
        segments[key] = (p, end)
        p = space(end)
    need(text[p] == "}" and not text[p + 1 : span.body_end].strip())
    return obj, segments


def locate(answer, segments, quote):
    need(type(quote) is str)
    text = answer.strip()
    i = text.find(quote)
    if i < 0 or not quote.strip():
        return ["absent"]
    if text.find(quote, i + 1) >= 0:
        return ["multiple"]
    places = [k for k, (a, b) in segments.items() if a <= i and i + len(quote) <= b]
    need(len(places) <= 1)
    section = places[0] if places else "outside"
    need(
        section
        in (
            "body",
            "annex",
            "root_causes",
            "explanation",
            "unexplained",
            "not_causes",
            "outside",
        )
    )
    return [section, i, len(quote)]


def audit_answer(root, store, marks, key, case, idx, target):
    folder = root / store[key]
    prompt = h.get(folder / "input.json")
    need(prompt["prompt"].startswith(grade.INSTRUCTIONS))
    text = json.loads(prompt["prompt"][len(grade.INSTRUCTIONS) :])["answer"]
    need(
        prompt
        == {"prompt": grade.prompt(case, text), "model": h.EDITOR, "effort": "high"}
    )
    answer = h.decode((folder / "events.jsonl").read_bytes(), folder, False)["result"]
    need(grade.inspect(case, answer) == marks[key])
    claim = answer["causes"][idx]
    need(claim["target"] == target)
    obj, ranges = fields(text)
    need(("annex" in ranges) == bool(key[1]))
    active = [
        i
        for i, x in enumerate(obj["root_causes"], 1)
        if target in trajectory.object_services(x["object"])
    ]
    rec = {
        "active": active,
        "explanation": len(obj.get("explanation", "")),
        "grade": marks[key]["causes"][idx],
        "success": marks[key]["success"],
        "quote": locate(text, ranges, claim["quote"]),
        "withdrawal_why": "撤回" in claim["why"],
        "withdrawal_note": "撤回" in answer["note"],
    }
    return text, obj, rec


def version(root, store, marks, s, move, case, idx, target):
    pair = [
        audit_answer(root, store, marks, (s, move, r), case, idx, target)
        for r in (1, 2)
    ]
    (text, obj, a), (text2, obj2, b) = pair
    need(text == text2 and obj == obj2)
    return obj, [a, b]


def summarize(rows):
    counts = {}
    for arm in ("before", "removed", "other"):
        values = [v[arm] for v in rows.values() if arm in v]
        need(all(a["active"] == b["active"] for a, b in values))
        good = [
            pair for pair in values if all(r["grade"] == ["对", "对"] for r in pair)
        ]
        hidden = [pair for pair in good if not pair[0]["active"]]
        counts[arm] = {
            "n": len(values),
            "visible": sum(bool(a["active"]) for a, b in values),
            "matched": len(good),
            "not_visible_matched": len(hidden),
            "full_pass": sum(all(r["success"] for r in pair) for pair in values),
            "hidden_pass": sum(all(r["success"] for r in pair) for pair in hidden),
            "quotes": dict(Counter(r["quote"][0] for p in values for r in p)),
            "hidden_quotes": dict(Counter(r["quote"][0] for p in hidden for r in p)),
            "withdrawal_why": sum(r["withdrawal_why"] for p in hidden for r in p),
            "withdrawal_either": sum(
                r["withdrawal_why"] or r["withdrawal_note"] for p in hidden for r in p
            ),
        }
    return counts


def recover(root):
    need(j.execute(root) == h.get(joint.DOC))
    joint.check()
    ids, marks = joint.read(h.get(joint.DOC))
    store = paths()
    need(store.keys() == marks.keys())
    variants = j.all_versions()
    rows = {}
    for (s, i), target in sorted(targets().items()):
        case = ids.get(s, s[:4])
        (idx,) = [
            n for n, t in enumerate(grade._truth(case)) if t["object"]["name"] == target
        ]
        orig, base = version(root, store, marks, s, (), case, idx, target)
        need(
            i in base[0]["active"] and orig["root_causes"][i - 1]["role"] == "secondary"
        )
        rows[s] = {"index": i, "before": base}
        for m in variants[s]:
            if len(m) != 1:
                continue
            arm = "removed" if m == (i,) else "other"
            obj, reads = version(root, store, marks, s, m, case, idx, target)
            keep = [x for k, x in enumerate(orig["root_causes"], 1) if k not in m]
            need(obj == {**orig, "root_causes": keep} and arm not in rows[s])
            rows[s][arm] = reads
    need(len(rows) == 14 and all("removed" in v for v in rows.values()))
    return {"rows": rows, "summary": summarize(rows)}


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and summarize(data["rows"]) == data["summary"])
    return data
