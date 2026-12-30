"""R273. Inspect unchanged eligibility on other reports. No hypothetical review counts as a repair."""

from __future__ import annotations

import json
from collections import Counter

from scripts import handoff_live_score as live
from scripts import nic_workorder_score as old
from scripts import summary_referral as rule

h, need, v, w = old.h, old.need, rule.v, old.w
DOC = rule.DOC.with_name("SUMMARY_TRANSFER.json")
DIGEST = "08005c62271cb56d9d59bc897af95cde960fbe909d2611843fd96bb1fcc18da8"


def ranges(text, items):
    """Require exact rendering of each object within the terminal array."""
    _, bounds = v.fields(text)
    start, end = bounds["root_causes"]
    raw = text.strip()
    need(raw[start] == "[" and raw[end - 1] == "]")
    dec = json.JSONDecoder()
    spans = []
    p = start + 1
    for i, item in enumerate(items):
        while raw[p].isspace():
            p += 1
        if i:
            need(raw[p] == ",")
            p += 1
            while raw[p].isspace():
                p += 1
        copy, finish = dec.raw_decode(raw, p)
        need(copy == item and finish < end)
        spans.append((p, finish))
        p = finish
    need(not raw[p : end - 1].strip())
    return spans


def inside(text, span, quote):
    if not span or not quote.strip():
        return False
    a, b = span
    start = text.strip().find(quote)
    return (
        a <= start
        and start + len(quote) <= b
        and text.strip().find(quote, start + 1) < 0
    )


def assess(text, case, grades):
    obj, status = v.io.diagnosis_block(text)
    if status != "complete":
        return {"status": status}
    roots = obj.get("root_causes")
    if not v.io.valid_batch_claims(roots) or not all(
        x.get("role") in ("primary", "secondary") for x in roots
    ):
        return {"status": "invalid_claims"}
    try:
        span = ranges(text, roots)
    except (ValueError, IndexError, KeyError):
        span = [None] * len(roots)
    truth = [t["object"]["name"] for t in v.grade._truth(case)]
    need(len(grades) == 2 and len(truth) == len(set(truth)))
    names = [v.trajectory.object_services(x["object"]) for x in roots]
    rows = []
    for i, item in enumerate(roots):
        if item["role"] != "secondary":
            continue
        clue = rule.clue(item["object"], obj.get("explanation"))
        entry = {"item": i + 1, "clue": clue}
        if len(names[i]) != 1:
            entry["state"] = "ambiguous"
        elif sum(names[i][0] in group for group in names) != 1:
            entry["state"] = "duplicated"
        elif names[i][0] not in truth:
            entry["state"] = "non_target"
        elif any(x is None for x in grades):
            entry["state"] = "missing"
        else:
            idx = truth.index(names[i][0])
            picked = [x["causes"][idx] for x in grades]
            need(all(x["target"] == truth[idx] for x in picked))
            calls = [[x["position"], x["mechanism"]] for x in picked]
            if calls[0] != calls[1]:
                entry["state"] = "disputed"
            elif calls[0] != ["对", "对"]:
                entry["state"] = "not_confirmed"
            else:
                entry["state"] = "matched"
                entry["located"] = [inside(text, span[i], x["quote"]) for x in picked]
        rows.append(entry)
    return {"status": "complete", "secondary": rows}


def trial(reports, panels, sources):
    # Read the public final answer of each existing judge, never private reasoning.
    answers = {k: [None, None] for k in reports}
    for folder, k, rep, score, nested in sources:
        if not score:
            continue
        text = reports[k]
        case = panels[k][0]
        make_prompt = old.r.prompt if nested else v.grade.prompt
        need(h.get(folder / "input.json")["prompt"] == make_prompt(case, text))
        raw = h.decode((folder / "events.jsonl").read_bytes(), folder, False)["result"]
        if nested:
            raw = raw["v4"]
        need(v.grade.inspect(case, raw) == score and answers[k][rep - 1] is None)
        answers[k][rep - 1] = raw
    return {
        k: {
            "meta": meta,
            **(
                assess(reports[k], meta[0], answers[k])
                if k in reports
                else {"status": "missing"}
            ),
        }
        for k, meta in panels.items()
    }


def other(root):
    lab = root / "isolated250"
    expected = h.get(live.DOC)
    live.check()
    options = live.live.CHECKS
    folder = root / "reports250a"
    need(live.grade.audit(lab, folder, **options) == expected["grades"])
    states, reports = live.grade.intake(lab, **options)
    panels = live.grade.identities(**options)
    sources = [
        (folder / j, k, rep, expected["grades"]["grade"][j]["marks"], False)
        for j, (k, rep) in live.grade.jobs(states, **options).items()
    ]
    older = w.q.t.intake(root / "isolated201")
    need(Counter(x["state"] for x in older.values()) == Counter(complete=3, timeout=1))
    need(
        all(
            x.get("list", []) == [] or [z["role"] for z in x["list"]] == ["primary"]
            for x in older.values()
        )
    )
    return trial(reports, panels, sources)


def current(root):
    data = old.check()["trial"]
    need(data == old.r.execute(root))
    _, reports = w.answers(root)
    panels = {j: [k[:4], k[-2:], a, rep] for j, (k, a, rep) in w.design().items()}
    sources = [
        (
            root / "ordergrades268a" / j,
            k,
            rep,
            (data["graders"][j]["marks"] or {}).get("v4"),
            True,
        )
        for j, (k, rep) in old.r.design(reports).items()
    ]
    return trial(reports, panels, sources)


def analyze(reports):
    reasons = Counter()
    tags = Counter()
    covered = [0, 0]
    groups = [0, 0]
    verified = [0, 0]
    missed = [[], []]
    offers = 0
    strict = 0
    for k, v0 in reports.items():
        rows = v0.get("secondary", [])
        offers += bool(rows)
        tags.update(r["clue"] for r in rows)
        reasons.update(r["state"] for r in rows)
        strict += sum(r["state"] == "matched" and all(r["located"]) for r in rows)
        for j in range(2):
            all_items = any(rule.triggered(r["clue"], bool(j)) for r in rows)
            for r in rows:
                if r["state"] != "matched":
                    continue
                hit = rule.triggered(r["clue"], bool(j))
                covered[j] += hit
                groups[j] += all_items
                verified[j] += hit and all(r["located"])
                if not hit:
                    missed[j].append([k, r["item"]])
    return {
        "status": dict(Counter(x["status"] for x in reports.values())),
        "offers": offers,
        "clues": dict(tags),
        "states": dict(reasons),
        "covered": covered,
        "joint": groups,
        "strict": strict,
        "strict_covered": verified,
        "misses": missed,
    }


def summarize(rows):
    now = rows["new"]
    return {
        "previous": analyze(rows["live"]),
        "workorders": analyze(now),
        "groups": {
            a: analyze({k: r for k, r in now.items() if r["meta"][2] == a})
            for a in w.ARMS
        },
    }


def recover(root):
    data = {"live": other(root), "new": current(root)}
    return {"rows": data, "score": summarize(data)}


def check():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and summarize(obj["rows"]) == obj["score"])
    return obj
