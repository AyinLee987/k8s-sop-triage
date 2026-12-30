"""R271. Pair frozen referral outcomes with active, independently addressable service names."""

from __future__ import annotations

import json
from collections import Counter

from scripts import grade_visibility as v
from scripts import handoff_referral_grades as p

j, g, h, need = v.j, v.grade, v.h, v.need
DOC = v.DOC.with_name("GRADE_COVERAGE.json")
DIGEST = "e4fa5930a334f3d103d18b998ea9cfcb9b364f7d38d5ec7086615c34393a6411"
MEASURES = ("v4", "readable", "any", "single")


def coverage(text, targets):
    need(
        targets
        and len(set(targets)) == len(targets)
        and set(targets) <= set(v.trajectory.SERVICES)
    )
    obj, status = v.io.diagnosis_block(text)
    roots = (obj or {}).get("root_causes")
    if obj is not None and not v.io.valid_batch_claims(roots):
        status = "invalid_claims"
    if status != "complete":
        return {"status": status, "n": len(targets), "any": None, "single": None}
    objects = [set(v.trajectory.object_services(r["object"])) for r in roots]
    return {
        "status": status,
        "n": len(targets),
        "any": sum(any(t in x for x in objects) for t in targets),
        "single": sum({t} in objects for t in targets),
    }


def read(root):
    need(j.execute(root) == h.get(v.joint.DOC))
    v.joint.check()
    ids, marks = v.joint.read(h.get(v.joint.DOC))
    paths = v.paths()
    need(paths.keys() == marks.keys())
    records = []
    for s, versions in sorted(j.all_versions().items()):
        case = ids.get(s, s[:4])
        targets = [x["object"]["name"] for x in g._truth(case)]
        for move in versions:
            first, second = [(s, move, r) for r in (1, 2)]
            prompt = h.get(root / paths[first] / "input.json")
            need(prompt == h.get(root / paths[second] / "input.json"))
            text = json.loads(prompt["prompt"].removeprefix(g.INSTRUCTIONS))["answer"]
            need(
                prompt
                == {"prompt": g.prompt(case, text), "model": h.EDITOR, "effort": "high"}
            )
            c = coverage(text, targets)
            records.append(
                {
                    "name": s,
                    "move": list(move),
                    **c,
                    "v4": all(marks[key]["success"] for key in (first, second)),
                }
            )
    return records


def qualifies(row, level):
    need(level in MEASURES)
    if not row["v4"] or level == "v4":
        return row["v4"]
    if row["status"] != "complete":
        return False
    return level == "readable" or row[level] == row["n"]


def changes(old, current, group):
    result = {
        "n": len(group),
        "read": sum(current[k]["status"] == "complete" for k in group),
    }
    for level in MEASURES:
        a, b = (
            {k for k in group if qualifies(pool[k], level)} for pool in (old, current)
        )
        result[level] = [len(a), len(b), len(b - a), len(a - b)]
    return result


def automatic(table, keys):
    out = {}
    for k in keys:
        row = table.get(k, {"items": {}, "manual": False})
        move = tuple(
            sorted(
                int(i) for i, (_, status) in row["items"].items() if status == "auto"
            )
        )
        need(not move or not row["manual"])
        out[k] = move
    return out


def snapshot(rows):
    data = Counter(r["status"] for r in rows)
    return {
        "status": dict(data),
        "targets": sum(r["n"] for r in rows),
        "read_targets": sum(r["n"] for r in rows if r["status"] == "complete"),
        "any": sum(r["any"] or 0 for r in rows),
        "single": sum(r["single"] or 0 for r in rows),
        "ambiguous": sorted({r["name"] for r in rows if r["single"] != r["any"]}),
        "missing_on_pass": sorted(
            {r["name"] for r in rows if r["v4"] and not qualifies(r, "single")}
        ),
    }


def summarize(records):
    grades = p.check()
    policy = p.policy.check()
    slots, groups, _, labels = j.prev.score.previous.archive()
    active = {k for k, r in slots.items() if r}
    need(len(active) == 33)
    groups = {
        **groups,
        "all": set(slots),
        "eligible": active,
        "outside": set(slots) - active,
    }
    pool = {(r["name"], tuple(r["move"])): r for r in records}
    need(
        len(pool) == len(records) == 137
        and set(pool) == {(s, m) for s, ms in j.all_versions().items() for m in ms}
    )
    old = {k: pool[k, ()] for k in slots}
    trials = []
    for trial, grade in zip(policy, grades, strict=True):
        report = {}
        for a in p.policy.ARMS:
            table = trial[a]["table"]
            need(set(table) == active)
            moves = automatic(table, slots)
            new = {k: pool[k, move] for k, move in moves.items()}
            pre = grade["success"]["policies"][a]
            totals = {
                key: changes(old, new, members) for key, members in groups.items()
            }
            need(all(totals[k]["v4"][1] == r["both"] for k, r in pre.items()))

            def passed(rows):
                return {k for k, r in rows.items() if qualifies(r, "single")}

            lost_true = sorted(
                {
                    k
                    for k, move in moves.items()
                    for i in move
                    if labels.get((k, i)) is False
                }
            )
            report[a] = {
                "counts": totals,
                "gain": sorted(passed(new) - passed(old)),
                "loss": sorted(passed(old) - passed(new)),
                "off_list": sorted(
                    k for k in new if new[k]["v4"] and not qualifies(new[k], "single")
                ),
                "true_removed": lost_true,
                "still_complete": [
                    k for k in lost_true if new[k]["single"] == new[k]["n"]
                ],
                "already_missing": [
                    k for k in lost_true if old[k]["single"] != old[k]["n"]
                ],
            }
        trials.append(report)
    return {
        "all_versions": snapshot(records),
        "original": snapshot(list(old.values())),
        "trials": trials,
    }


def recover(root):
    rows = read(root)
    return {"records": rows, "summary": summarize(rows)}


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and summarize(data["records"]) == data["summary"])
    return data
